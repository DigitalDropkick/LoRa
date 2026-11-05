import os
import stat

import pytest

from meshdeck import shell_scripts
from meshdeck.shell_scripts import ScriptError, create, discover, load, main


def script(directory, filename="health.sh", source=b"printf healthy\\n\n"):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / filename
    path.write_bytes(source)
    path.chmod(0o600)
    return path


def test_discovery_and_snapshot_preserve_literal_arguments(tmp_path):
    directory = tmp_path / "scripts"
    source = "printf '%s\\n' \"$@\"\n"
    script(directory, source=source.encode())
    script(directory, "temperature.py", b"print('temperature')\n")
    assert discover(directory) == [
        {"name": "health", "language": "sh"},
        {"name": "temperature", "language": "python"},
    ]
    args = ["; touch /work/marker", "$(id)", "two words", "café"]
    result = load("health", args, directory)
    assert result == {"name": "health", "language": "sh", "source": source, "args": args}
    (directory / "health.sh").write_text("changed")
    assert result["source"] == source


@pytest.mark.parametrize("name", ["../secret", "Health", "a/b", "-bad", "a" * 33])
def test_bad_run_words_rejected_before_read(tmp_path, name):
    with pytest.raises(ScriptError):
        load(name, [], tmp_path)


@pytest.mark.parametrize("source", [b"", b"\x00", b"\xff", b"x" * 32769])
def test_invalid_sources_rejected(tmp_path, source):
    script(tmp_path, source=source)
    with pytest.raises(ScriptError):
        load("health", [], tmp_path)


def test_symlink_directory_ancestors_and_file_rejected(tmp_path):
    real = tmp_path / "real"
    target = script(real)
    link = tmp_path / "alias"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ScriptError):
        discover(link)
    sub = real / "sub"
    script(sub)
    with pytest.raises(ScriptError):
        discover(link / "sub")
    (real / "alias.sh").symlink_to(target)
    with pytest.raises(ScriptError):
        load("alias", [], real)


def test_writable_hardlink_and_fifo_rejected_without_blocking(tmp_path):
    target = script(tmp_path)
    target.chmod(0o666)
    with pytest.raises(ScriptError):
        load("health", [], tmp_path)
    target.chmod(0o600)
    os.link(target, tmp_path / "alias.sh")
    with pytest.raises(ScriptError):
        load("health", [], tmp_path)
    os.mkfifo(tmp_path / "pipe.sh", mode=0o600)
    with pytest.raises(ScriptError):
        load("pipe", [], tmp_path)
    tmp_path.chmod(0o777)
    with pytest.raises(ScriptError):
        discover(tmp_path)


def test_unknown_ambiguous_and_too_many_entries(tmp_path):
    assert discover(tmp_path / "missing") == []
    script(tmp_path)
    with pytest.raises(ScriptError, match="Unknown"):
        load("unknown", [], tmp_path)
    script(tmp_path, "health.py", b"print('ok')")
    with pytest.raises(ScriptError, match="Ambiguous"):
        load("health", [], tmp_path)
    directory = tmp_path / "many"
    directory.mkdir(mode=0o700)
    for index in range(65):
        (directory / f"entry-{index}.txt").touch()
    with pytest.raises(ScriptError, match="64-entry"):
        discover(directory)


@pytest.mark.parametrize("args", [["x"] * 17, ["é" * 513], ["\x00"], [3], "text"])
def test_argument_bounds(tmp_path, args):
    script(tmp_path)
    with pytest.raises(ScriptError):
        load("health", args, tmp_path)


def test_templates_are_private_nonclobbering_and_check_does_not_execute(tmp_path, capsys):
    directory = tmp_path / "scripts"
    created = create("health", directory=directory)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(created.stat().st_mode) == 0o600
    assert created.stat().st_nlink == 1
    original = created.read_bytes()
    with pytest.raises(ScriptError):
        create("health", "python", directory)
    assert created.read_bytes() == original
    create("report", "python", directory)
    marker = tmp_path / "must-not-execute"
    created.write_text(f"touch '{marker}'\n")
    assert main(["--directory", str(directory), "check"]) == 0
    assert not marker.exists()
    assert "Checked: health, report" in capsys.readouterr().out
    created.write_text("if then nonsense\n")
    with pytest.raises(SystemExit) as error:
        main(["--directory", str(directory), "check", "health"])
    assert error.value.code == 2


def test_default_directory_cli_and_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(shell_scripts, "default_directory", lambda: tmp_path / "scripts")
    assert main(["new", "hello", "--language", "python"], as_json=True) == 0
    assert '"name": "hello"' in capsys.readouterr().out
    assert main(["list"]) == 0
    assert "hello (python)" in capsys.readouterr().out
