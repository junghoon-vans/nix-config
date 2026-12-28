local pending = {}
local interval = 250
local timeout = 120000

local function focused_tab(cx)
	local pane = cx.session:focused()
	return if pane then cx.session:tab_of(pane) else nil
end

local function current_session(cx)
	for _, session in ipairs(cx.session:sessions()) do
		if session.current then
			return session
		end
	end
end

local function scoped_panes(cx, session, tab)
	local tabs = {}
	if tab then
		tabs[tab] = true
	else
		for _, id in ipairs(session.tabs) do
			tabs[id] = true
		end
	end

	local agents = {}
	for _, agent in ipairs(cx.agents:list()) do
		agents[agent.pane] = agent
	end
	local panes = {}
	for _, pane in ipairs(cx.session:panes()) do
		local agent = agents[pane.pane]
		-- Parked panes have no tab; the agent row still identifies their session.
		if (pane.tab and tabs[pane.tab]) or (not tab and pane.parked and agent and agent.session == session.id) then
			panes[pane.pane] = pane
		end
	end
	return panes, agents
end

local function live_omp(cx, pane, agent)
	if type(pane.exited) == "number" or not (agent or pane.program == "omp") then
		return false
	end
	local surface = cx.session:surface(pane.pane, { root = "dock" })
	local is_omp = type(surface) == "table" and surface.surface.role == "omp.session"
	return is_omp or pane.program == "omp", if is_omp then surface else nil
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

local function warn(cx, request, message)
	cx:toast("warning", message .. "; " .. request.scope .. " kept open.")
end

local function run_cleanup(mode, data, callback)
	local ok, err = pcall(function()
		tern.process.run({ "/run/current-system/sw/bin/python3", "-I", tern.plugin.dir .. "/worktree-cleanup.py", mode }, {
			stdin = tern.json.encode(data),
			timeout_ms = if mode == "discover" then 3000 else 60000,
		}, function(result, cx)
			if result.status == 0 then
				local decoded, value = pcall(tern.json.decode, result.stdout)
				if decoded then
					callback(value, cx)
					return
				end
			end
			tern.log.warn("Worktree cleanup " .. mode .. " failed: " .. (result.stderr or ""))
			callback(nil, cx)
		end)
	end)
	if not ok then
		tern.log.warn(tostring(err))
	end
	return ok
end

local function cleanup_after_close(request, tries)
	tern.timer(interval, function(cx)
		if not cx then return end
		local host
		for _, item in ipairs(cx.hosts:list()) do
			if item.kind == "local" and item.id == request.host then
				host = item
				break
			end
		end
		if not host then return end
		-- A cancelled close or a session switch must not trigger a removal.
		for _, id in ipairs(host.panes) do
			if request.panes[id] then
				if tries > 1 then cleanup_after_close(request, tries - 1) end
				return
			end
		end
		local paths = {}
		local agents = {}
		for _, agent in ipairs(cx.agents:list()) do
			agents[agent.pane] = agent
		end
		for _, id in ipairs(host.panes) do
			local pane = cx.session:pane(id)
			local agent = agents[id]
			if pane and pane.cwd then table.insert(paths, pane.cwd) end
			if agent and agent.cwd then table.insert(paths, agent.cwd) end
		end
		run_cleanup("remove", { candidates = request.cleanup, open_paths = paths }, function(result, nextCx)
			if not nextCx then return end
			if not result or #result.failed > 0 then
				nextCx:toast("warning", "Could not remove some linked worktrees")
			end
			if result and #result.removed > 0 then
				nextCx:toast("success", "Removed linked worktrees", table.concat(result.removed, ", "))
			end
		end)
	end)
end

local function same_roots(before, after)
	for id, cwd in pairs(before) do
		if after[id] ~= cwd then return false end
	end
	for id in pairs(after) do
		if not before[id] then return false end
	end
	return true
end

local function wait_for_exit(cx, request)
	local session = current_session(cx)
	if not session or session.id ~= request.session or session.locked or (request.tab and focused_tab(cx) ~= request.tab) then
		pending[request.session] = nil
		return
	end

	local panes, agents = scoped_panes(cx, session, request.tab)
	local waiting = false
	for id in pairs(request.exits) do
		local pane = panes[id] or cx.session:pane(id)
		if pane then
			local exited = pane.exited == 0 or (pane.at_prompt and not pane.running and pane.last and pane.last.status == 0)
			-- A parked terminal can stop being an agent before its shell reports the exit.
			if not panes[id] and not (not request.tab and pane.parked and not agents[id]) then
				pending[request.session] = nil
				return
			end
			waiting = waiting or not exited
		else
			-- Preserve native close behavior, but don't remove a child when
			-- the parent's exit status was not observed.
			request.cleanup = nil
		end
	end

	if waiting and request.remaining > 0 then
		request.remaining -= interval
		tern.timer(interval, function(next_cx)
			local ok, err = pcall(wait_for_exit, next_cx, request)
			if not ok then
				pending[request.session] = nil
				warn(next_cx, request, "Could not confirm graceful OMP exit")
				tern.log.warn(tostring(err))
			end
		end)
		return
	end

	pending[request.session] = nil
	if waiting then
		warn(cx, request, "OMP exit not confirmed")
		return
	end
	for id, pane in pairs(panes) do
		if not request.panes[id] or live_omp(cx, pane, agents[id]) then
			warn(cx, request, "Panes changed while waiting for OMP to exit")
			return
		end
	end
	cx:command(request.command)
	if request.cleanup then cleanup_after_close(request, 8) end
end

local function close(cx, session, request)
	local panes, agents = scoped_panes(cx, session, request.tab)
	request.panes = panes
	request.exits = {}
	local roots = {}
	for id, pane in pairs(panes) do
		local agent = agents[id]
		local is_omp, surface = live_omp(cx, pane, agent)
		if is_omp then
			-- With a root selector, the SDK returns the selected node in main.
			local draft = surface and surface.main and composer(surface.main)
			local editor, blocked
			if draft then
				editor, blocked = empty_editor(draft)
			end
			if not agent or agent.state ~= "idle" or not editor or blocked then
				cx:toast("warning", "OMP is busy or its composer is not empty and ready. Finish the work or use /exit.")
				return true
			end
			request.exits[id] = { ev = "send", sf = surface.surface.id, id = editor, text = "/exit" }
			if agent.cwd and string.sub(agent.cwd, 1, 1) == "/" then roots[id] = agent.cwd end
		end
	end
	if not next(request.exits) then
		return false
	end

	-- Record linked children before /exit can remove their parent's checkout.
	-- Tab closes and remote sessions retain the original behavior.
	if request.roots then
		if not same_roots(request.roots, roots) then request.cleanup = nil end
	elseif not request.tab and next(roots) and cx.hosts:current().kind == "local" then
		request.roots = roots
		request.host = cx.hosts:current().id
		local paths = {}
		for _, path in pairs(roots) do table.insert(paths, path) end
		pending[request.session] = true
		if run_cleanup("discover", paths, function(result, nextCx)
			pending[request.session] = nil
			if not nextCx then return end
			local active = current_session(nextCx)
			if not active or active.id ~= request.session or active.locked then return end
			if type(result) == "table" and #result > 0 then request.cleanup = result end
			local ok, handled = pcall(close, nextCx, active, request)
			if not ok then
				pending[request.session] = nil
				warn(nextCx, request, "Could not request a graceful OMP exit")
				tern.log.warn(tostring(handled))
			elseif not handled then
				nextCx:command(request.command)
			end
		end) then
			return true
		end
		pending[request.session] = nil
	end

	-- Preflight the entire scope before sending to any live composer.
	for id, event in pairs(request.exits) do
		cx.session:event(id, event)
	end
	pending[request.session] = true
	wait_for_exit(cx, request)
	return true
end

local function override_close(command, scope)
	tern.override(command, function(cx)
		local request = { command = command, scope = scope, exits = {}, remaining = timeout }
		local ok, handled = pcall(function()
			local session = current_session(cx)
			if not session or session.locked then
				return false
			end
			if pending[session.id] then
				return true
			end
			request.session = session.id
			if command == "close_tab" then
				request.tab = focused_tab(cx)
				if not request.tab then
					return false
				end
			end
			return close(cx, session, request)
		end)
		if not ok then
			if request.session then
				pending[request.session] = nil
			end
			warn(cx, request, "Could not request a graceful OMP exit")
			tern.log.warn(tostring(handled))
			return true
		end
		return handled
	end)
end

override_close("close_tab", "tab")
override_close("close_session", "session")
