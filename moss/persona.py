"""The owner's editable local persona. Its body is never a generation prompt."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def _name(value):
    if (not isinstance(value, str) or not value.strip() or len(value.splitlines()) != 1
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError("人格名称须为一行非空文本。")
    return value.strip()


def _path(store):
    path = store.path.parent / "PERSONA.md"
    if path.is_symlink():
        raise ValueError("PERSONA.md 应保存在当前工作区中。")
    return path


def read_persona(store):
    """Read the active file, or the owner's settings from a pre-file workspace."""
    path = _path(store)
    try:
        document = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        legacy = [record["content"] for record in store.records("personality")
                  if record["origin"] == "owner_setting"]
        return {"name": store.name, "settings": "\n\n".join(legacy),
                "source": "personality_records" if legacy else "workspace"}
    except UnicodeDecodeError as exc:
        raise ValueError("请将 PERSONA.md 保存为 UTF-8 文本。") from exc

    # A plain-text settings file is also valid. The first nonblank line can
    # provide an explicit name as a Markdown level-one heading.
    lines = document.splitlines(keepends=True)
    for index, line in enumerate(lines):
        heading = line.strip()
        if heading:
            if heading.startswith("# ") and heading[2:].strip():
                return {"name": _name(heading[2:]), "settings": "".join(lines[index + 1:]).lstrip("\n"),
                        "source": "PERSONA.md"}
            break
    return {"name": store.name, "settings": document, "source": "PERSONA.md"}


def initialize_persona(store, requested_name=None):
    """Create the local file once, preserving existing settings and concurrent edits."""
    path = _path(store)
    if requested_name is not None:
        requested_name = _name(requested_name)
    current = read_persona(store)
    if current["source"] == "PERSONA.md":
        return current["name"]

    name = requested_name or store.name
    handle = NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent,
                                prefix=".moss-persona-", delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(f"# {name}\n\n" + current["settings"])
        # Publish completely written text without ever replacing a user's file.
        try:
            if os.name == "nt":
                os.rename(temporary, path)
            else:
                os.link(temporary, path)
        except FileExistsError:
            return read_persona(store)["name"]
        return name
    finally:
        temporary.unlink(missing_ok=True)
