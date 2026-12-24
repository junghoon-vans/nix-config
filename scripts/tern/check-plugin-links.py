import sys
import tomllib
from pathlib import Path


def find_conflicts(directory: Path, managed: set[str]) -> list[Path]:
    if not directory.exists():
        return []
    conflicts = []
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_file() and entry.suffix == ".path":
            if entry.stem in managed:
                conflicts.append(entry)
                continue
            try:
                package = Path(entry.read_text(encoding="utf-8").strip())
            except (OSError, UnicodeError):
                continue
            if not package.is_absolute():
                continue
        elif entry.is_dir() and entry.name not in managed:
            package = entry
        else:
            # Home Manager checks collisions at the managed destination itself.
            continue
        try:
            with (package / "plugin.toml").open("rb") as manifest:
                plugin_id = tomllib.load(manifest).get("id")
        except (OSError, ValueError):
            continue
        if isinstance(plugin_id, str) and plugin_id in managed:
            conflicts.append(entry)
    return conflicts


if __name__ == "__main__":
    conflicts = find_conflicts(Path(sys.argv[1]), set(sys.argv[2:]))
    for entry in conflicts:
        print(
            f"Tern plugin conflict: {entry} duplicates a Home Manager plugin. "
            "Unlink or move the manual plugin before switching.",
            file=sys.stderr,
        )
    sys.exit(bool(conflicts))
