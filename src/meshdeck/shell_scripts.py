"""Local script library for authenticated MeshDeck run words.

This module reads operator-installed source and returns a bounded snapshot.
Only shell_runner executes it, inside the existing sandbox. No radio packet can
create or edit library files, and no script directory is mounted into a worker.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import stat
import subprocess
from pathlib import Path

MAX_SOURCE_BYTES = 32 * 1024
MAX_ENTRIES = 64
MAX_ARGUMENTS = 16
MAX_ARGUMENT_BYTES = 1024
NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
LANGUAGES = {".sh": "sh", ".py": "python"}


class ScriptError(ValueError):
    """The selected library or script cannot safely be used."""


def default_directory() -> Path:
    return Path(
        os.environ.get("MESHDECK_SCRIPTS_DIR") or (Path.home() / ".local/share/meshdeck/scripts")
    )


def _name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ScriptError(
            "Run word must start with a-z and use 1-32 lowercase letters, digits, _ or -"
        )
    return value


def _arguments(args):
    if not isinstance(args, (list, tuple)) or len(args) > MAX_ARGUMENTS:
        raise ScriptError("Scripts accept at most 16 arguments")
    if any(not isinstance(arg, str) or "\x00" in arg for arg in args):
        raise ScriptError("Arguments must be text without NUL bytes")
    try:
        size = sum(len(arg.encode("utf-8")) for arg in args)
    except UnicodeEncodeError as exc:
        raise ScriptError("Arguments must be valid UTF-8") from exc
    if size > MAX_ARGUMENT_BYTES:
        raise ScriptError("Arguments exceed the 1024-byte limit")
    return list(args)


@contextlib.contextmanager
def _directory(directory=None, *, create=False):
    """Walk with directory FDs so parent or final symlinks cannot redirect reads."""
    path = Path(directory) if directory is not None else default_directory()
    if ".." in path.parts:
        raise ScriptError("Script directory must not contain ..")
    path = path.absolute()
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in path.parts[1:]:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=fd)
            child = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd
            )
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ScriptError("Script directory must be owned by you and not group/world writable")
        yield fd, path
    finally:
        os.close(fd)


def _entries(fd):
    entries = {}
    with os.scandir(fd) as scan:
        for count, entry in enumerate(scan, 1):
            if count > MAX_ENTRIES:
                raise ScriptError("Script directory exceeds the 64-entry limit")
            path = Path(entry.name)
            language = LANGUAGES.get(path.suffix)
            if language is None or not NAME.fullmatch(path.stem):
                continue
            if path.stem in entries:
                raise ScriptError(f"Ambiguous run word: {path.stem} has both .sh and .py files")
            entries[path.stem] = (entry.name, language)
    return entries


def _source(fd, filename):
    # O_NONBLOCK prevents a malicious/replaced FIFO from blocking before fstat.
    child = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=fd)
    try:
        before = os.fstat(child)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ScriptError("Scripts must be regular files without hardlinks or symlinks")
        if before.st_uid != os.getuid() or before.st_mode & 0o022:
            raise ScriptError("Scripts must be owned by you and not group/world writable")
        if not 0 < before.st_size <= MAX_SOURCE_BYTES:
            raise ScriptError("Script source must contain 1-32768 bytes")
        chunks, size = [], 0
        while size <= MAX_SOURCE_BYTES:
            chunk = os.read(child, min(4096, MAX_SOURCE_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        after = os.fstat(child)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise ScriptError("Script changed while being read; retry after saving it")
    finally:
        os.close(child)
    if not 0 < size <= MAX_SOURCE_BYTES:
        raise ScriptError("Script source must contain 1-32768 bytes")
    try:
        source = b"".join(chunks).decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ScriptError("Script source must be valid UTF-8") from exc
    if "\x00" in source:
        raise ScriptError("Script source must not contain NUL bytes")
    return source


def discover(directory=None):
    """Return validated names/languages only. A missing library is simply empty."""
    try:
        with _directory(directory) as (fd, _):
            entries = _entries(fd)
            result = []
            for name, (filename, language) in sorted(entries.items()):
                _source(fd, filename)
                result.append({"name": name, "language": language})
            return result
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ScriptError(
            "Script library cannot be read safely; check paths and permissions"
        ) from exc


def load(name, args, directory=None):
    """Snapshot one script and literal arguments for the isolated execution worker."""
    name, args = _name(name), _arguments(args)
    try:
        with _directory(directory) as (fd, _):
            entries = _entries(fd)
            if name not in entries:
                raise ScriptError(f"Unknown script: {name}. Use !sh scripts to list run words")
            filename, language = entries[name]
            source = _source(fd, filename)
            return {"name": name, "language": language, "source": source, "args": args}
    except OSError as exc:
        raise ScriptError("Script cannot be read safely; check paths and permissions") from exc


def create(name, language="sh", directory=None):
    """Publish a complete template without replacing an existing operator file."""
    name = _name(name)
    if language not in LANGUAGES.values():
        raise ScriptError("Language must be sh or python")
    suffix = ".sh" if language == "sh" else ".py"
    source = (
        "#!/bin/sh\nset -eu\n"
        f"printf '%s\\n' '{name}: sandbox script ready'\n"
        'for argument in "$@"; do\n    printf \'argument: %s\\n\' "$argument"\ndone\n'
        if language == "sh"
        else "#!/usr/bin/python3\nimport sys\n\n"
        f"print('{name}: sandbox script ready')\n"
        'for argument in sys.argv[1:]:\n    print(f"argument: {argument}")\n'
    )
    try:
        with _directory(directory, create=True) as (fd, path):
            entries = _entries(fd)
            if name in entries:
                raise ScriptError(f"A script already uses the run word: {name}")
            with os.scandir(fd) as scan:
                for count, _ in enumerate(scan, 1):
                    if count >= MAX_ENTRIES:
                        raise ScriptError("Script directory has no room within its 64-entry limit")
            temporary = ".new-" + secrets.token_hex(12)
            output = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=fd,
            )
            try:
                with os.fdopen(output, "wb") as stream:
                    stream.write(source.encode("utf-8"))
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(
                    temporary, name + suffix, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False
                )
                os.fsync(fd)
            finally:
                os.unlink(temporary, dir_fd=fd)
            return path / (name + suffix)
    except OSError as exc:
        raise ScriptError(
            "Script could not be created safely; no existing file was overwritten"
        ) from exc


def _check(script):
    if script["language"] == "python":
        try:
            compile(script["source"], script["name"] + ".py", "exec")
        except (SyntaxError, ValueError) as exc:
            raise ScriptError(f"Python syntax check failed: {script['name']}") from exc
    else:
        try:
            result = subprocess.run(
                ["/bin/sh", "-n"],
                input=script["source"].encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                close_fds=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ScriptError("Shell syntax check could not finish") from exc
        if result.returncode:
            raise ScriptError(f"Shell syntax check failed: {script['name']}")


def main(argv=None, *, as_json=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, help="Local script library directory")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="List valid local run words")
    new = sub.add_parser("new", help="Create a template without replacing existing scripts")
    new.add_argument("name")
    new.add_argument("--language", choices=["sh", "python"], default="sh")
    check = sub.add_parser("check", help="Validate permissions, size and syntax without execution")
    check.add_argument("name", nargs="?")
    args = parser.parse_args(argv)
    try:
        if args.action == "new":
            path = create(args.name, args.language, args.directory)
            result = {"name": args.name, "path": str(path), "language": args.language}
            output = f"Created {path}\nEdit locally, then send: !sh run {args.name}"
        else:
            items = discover(args.directory)
            if args.action == "check":
                names = [args.name] if args.name else [item["name"] for item in items]
                for name in names:
                    _check(load(name, [], args.directory))
                result = {"checked": names}
                output = "Checked: " + (", ".join(names) or "no scripts")
            else:
                result = {"scripts": items, "directory": str(args.directory or default_directory())}
                output = "\n".join(f"{item['name']} ({item['language']})" for item in items)
                output = output or "No scripts yet. Create one with: meshdeck scripts new health"
        print(json.dumps(result, indent=2) if as_json else output)
        return 0
    except ScriptError as exc:
        parser.exit(2, f"Refused: {exc}\n")


if __name__ == "__main__":
    main()
