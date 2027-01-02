"""Writing transcriptions as Markdown."""

import os
import threading
from pathlib import Path

from . import config, db, library, queries, services

# Two exports at once would write the same temporary files.
_lock = threading.Lock()


def markdown(document_id: int) -> str:
    """The current text of every page that has one, in order."""
    rows = db.all_rows(
        "SELECT p.source_file, p.page_number, v.text FROM pages p "
        "JOIN versions v ON v.id = p.current_version_id WHERE p.document_id = ? "
        "ORDER BY p.page_number", (document_id,))
    blocks = [f"<!-- {row['source_file']} p. {row['page_number']} -->\n\n{text}\n"
              for row in rows if (text := row["text"].strip("\n")).strip()]
    return "\n".join(blocks)


def file_names() -> dict[int, str]:
    """{document id: name of its Markdown file}, each name used only once."""
    root_name = library.library_dir().name
    rows = db.all_rows("SELECT id, path FROM documents ORDER BY id")
    names, used = {}, set()
    for row in rows:
        path = root_name if row["path"] == "." else row["path"]
        # File systems allow at most 255 bytes.
        base = path.replace("/", "_").encode()[:200].decode("utf-8", "ignore")
        name, number = base, 1
        while name.casefold() in used:
            number += 1
            name = f"{base} ({number})"
        used.add(name.casefold())
        names[row["id"]] = name + ".md"
    return names


def _write(path: Path, text: str) -> None:
    """Replace the file in one step, so that it is never half written."""
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def export(document_id: int | None) -> dict:
    """Write one file per document that has any text."""
    if document_id is not None:
        services.get_document(document_id)
        ids = [document_id]
    else:
        ids = list(queries.document_order())
    folder = config.export_dir()
    folder.mkdir(parents=True, exist_ok=True)
    names, written = file_names(), []
    with _lock:
        for id_ in ids:
            text = markdown(id_)
            if text:
                _write(folder / names[id_], text)
                written.append(names[id_])
    return {"dir": str(folder), "written": written}
