local pending = {}
local interval = 250
local timeout = 120000

local function focused_tab(cx)
	local pane = cx.session:focused()
	return if pane then cx.session:tab_of(pane) else nil
end

local function composer(node)
	if node.p and (node.p.composerPart == "composer" or node.p.role == "omp.editor") then
		return node
	end
	for _, child in ipairs(node.c or {}) do
		local found = composer(child)
		if found then
			return found
		end
	end
end

local function empty_editor(node)
	local props = node.p or {}
	if node.more or props.ask or props.folded or props.composerPart == "exit" then
		return nil, true
	end
	if (props.composerPart == "attachments" or props.role == "omp.composer.chips") and node.c and #node.c > 0 then
		return nil, true
	end
	if node.k == "editor" then
		if props.text == "" and props.sendable and not (props.hidden or props.disabled or props.readonly) then
			return node.id, false
		end
		return nil, true
	end
	local editor
	for _, child in ipairs(node.c or {}) do
		local id, blocked = empty_editor(child)
		if blocked or (editor and id) then
			return nil, true
		end
		editor = editor or id
	end
	return editor, false
end

local function wait_for_exit(cx, tab, request)
	local waiting = false
	for pane in pairs(request.targets) do
		local info = cx.session:pane(pane)
		if info then
			if info.tab ~= tab then
				pending[tab] = nil
				return
			end
			if info.exited ~= 0 and not (info.at_prompt and not info.running and info.last and info.last.status == 0) then
				waiting = true
			end
		end
	end

	if waiting then
		if request.remaining <= 0 then
			pending[tab] = nil
			cx:toast("warning", "OMP exit not confirmed; tab kept open.")
			return
		end
		request.remaining -= interval
		tern.timer(interval, function(next_cx)
			wait_for_exit(next_cx, tab, request)
		end)
		return
	end

	pending[tab] = nil
	if focused_tab(cx) ~= tab then
		return
	end
	for _, pane in ipairs(cx.session:panes()) do
		if pane.tab == tab and (not request.panes[pane.pane] or (pane.program == "omp" and type(pane.exited) ~= "number")) then
			return
		end
	end
	cx:command("close_tab")
end

local function close_tab(cx)
	local tab = focused_tab(cx)
	if not tab then
		return false
	end
	if pending[tab] then
		return true
	end
	for _, session in ipairs(cx.session:sessions()) do
		if session.current and session.locked then
			return false
		end
	end

	local request = { panes = {}, targets = {}, remaining = timeout }
	local states = {}
	for _, agent in ipairs(cx.agents:list()) do
		states[agent.pane] = agent.state
	end
	local exits = {}
	for _, pane in ipairs(cx.session:panes()) do
		if pane.tab == tab then
			request.panes[pane.pane] = true
			local state = states[pane.pane]
			if (state or pane.program == "omp") and type(pane.exited) ~= "number" then
				local surface = cx.session:surface(pane.pane, { root = "dock" })
				local is_omp = surface and surface.surface.role == "omp.session"
				if is_omp or pane.program == "omp" then
					-- With a root selector, the SDK returns the selected node in main.
					local draft = is_omp and surface.main and composer(surface.main)
					local editor, blocked
					if draft then
						editor, blocked = empty_editor(draft)
					end
					if state ~= "idle" or not editor or blocked then
						cx:toast("warning", "OMP is busy or its composer is not empty and ready. Finish the work or use /exit.")
						return true
					end
					exits[pane.pane] = { ev = "send", sf = surface.surface.id, id = editor, text = "/exit" }
					request.targets[pane.pane] = true
				end
			end
		end
	end
	if not next(exits) then
		return false
	end

	-- Send a command to the live composer, not keystrokes to a possibly returned shell.
	for pane, event in pairs(exits) do
		cx.session:event(pane, event)
	end
	pending[tab] = request
	wait_for_exit(cx, tab, request)
	return true
end

tern.override("close_tab", function(cx)
	local ok, handled = pcall(close_tab, cx)
	if not ok then
		cx:toast("warning", "Could not request a graceful OMP exit; tab kept open.")
		tern.log.warn(tostring(handled))
		return true
	end
	return handled
end)
