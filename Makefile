.DEFAULT_GOAL := help

.PHONY: help check inventory inventory-check skills skills-check bootstrap switch sudo-auth-off sudo-auth-on nix-upgrade home-manager-backups-cleanup brew-update brew-outdated brew-upgrade

help:
	@printf '%s\n' \
	  'make check                                      Run the same validation checks as CI' \
	  'make inventory                                  Generate the managed app and tool inventory from Nix' \
	  'make inventory-check                            Check inventory synchronization without writing' \
	  'make skills                                     Generate the agent skill inventory from apm.yml' \
	  'make skills-check                               Check skill inventory synchronization without writing' \
	  'make bootstrap HOST=<host>                      Bootstrap, activate, and deploy locked agent skills' \
	  'make switch HOST=<host>                         Activate and deploy locked agent skills' \
	  'make apple-intelligence-off                     Review and confirm Apple Intelligence model removal' \
	  'make sudo-auth-off                              Allow all sudo commands without authentication for the current user' \
	  'make sudo-auth-on                               Remove this local exception and clear cached sudo credentials' \
	  'make nix-upgrade                                Upgrade Determinate Nix if below the required version' \
	  'make brew-update                                Update only the Homebrew tap pins in flake.lock' \
	  'make brew-outdated                              List upgrades using the currently activated taps' \
	  'make brew-upgrade                               Upgrade eligible installed Homebrew packages' \
	  'make brew-upgrade PACKAGE=neovim                Upgrade one formula or cask without updating taps' \
	  'make worktree-report                            Report local Paseo and OMP cleanup candidates without deleting' \
	  'make worktree-cleanup                           Review and confirm cleanup of one Paseo or OMP worktree or artifact' \
	  'make home-manager-backups-cleanup               List backups older than 30 days' \
	  'make home-manager-backups-cleanup CONFIRM=1     Delete listed backups' \
	  'make home-manager-backups-cleanup KEEP_DAYS=90  Set the retention period'

check:
	nix develop --no-write-lock-file --command ./scripts/validation/check.sh

inventory:
	python3 -B scripts/docs/update-inventory.py

inventory-check:
	python3 -B scripts/docs/update-inventory.py --check

skills:
	python3 -B scripts/docs/update-skills.py

skills-check:
	python3 -B scripts/docs/update-skills.py --check

.PHONY: apple-intelligence-off
apple-intelligence-off:
	removemacai off

.PHONY: worktree-report worktree-cleanup
worktree-report:
	python3 -B scripts/maintenance/worktree-report.py

worktree-cleanup:
	python3 -B scripts/maintenance/worktree-report.py --clean

home-manager-backups-cleanup:
	KEEP_DAYS="$(or $(KEEP_DAYS),30)" CONFIRM="$(or $(CONFIRM),0)" ./scripts/nix/home-manager-backups-cleanup.sh

bootstrap:
	@test -n "$(HOST)" || { printf '%s\n' 'Set HOST, for example: make bootstrap HOST=junghoonui-MacBookAir' >&2; exit 2; }
	./scripts/nix/bootstrap.sh "$(HOST)" "$(CURDIR)"

switch:
	@test -n "$(HOST)" || { printf '%s\n' 'Set HOST, for example: make switch HOST=junghoonui-MacBookAir' >&2; exit 2; }
	./scripts/nix/determinate-nix.sh check
	sudo -H darwin-rebuild switch --flake .#$(HOST)
	sudo -H nix-env --profile /nix/var/nix/profiles/system --delete-generations old
	sudo -H nix-collect-garbage

sudo-auth-off:
	/usr/bin/sudo -- /bin/bash ./scripts/nix/passwordless-sudo.sh enable
	/usr/bin/sudo -n -k -- /usr/bin/true

sudo-auth-on:
	/usr/bin/sudo -- /bin/bash ./scripts/nix/passwordless-sudo.sh disable
	/usr/bin/sudo -K

nix-upgrade:
	./scripts/nix/determinate-nix.sh upgrade

brew-update:
	./scripts/homebrew/update.sh update

brew-outdated:
	./scripts/homebrew/update.sh outdated

brew-upgrade:
	./scripts/homebrew/update.sh upgrade "$(PACKAGE)"
