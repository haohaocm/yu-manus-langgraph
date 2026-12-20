from cleanup import main


def _make(tmp_path):
    (tmp_path / "a.tmp").write_text("x", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.tmp").write_text("x", encoding="utf-8")
    (tmp_path / "keep.txt").write_text("x", encoding="utf-8")


def test_dry_run_keeps_files(tmp_path, capsys):
    _make(tmp_path)
    assert main([str(tmp_path), "--dry-run"]) == 2
    out = capsys.readouterr().out
    assert out.count("would delete:") == 2
    assert "deleted:" not in out.replace("would delete:", "")
    assert (tmp_path / "a.tmp").exists() and (tmp_path / "sub" / "b.tmp").exists()


def test_real_delete(tmp_path, capsys):
    _make(tmp_path)
    assert main([str(tmp_path)]) == 2
    out = capsys.readouterr().out
    assert out.count("deleted:") == 2
    assert not (tmp_path / "a.tmp").exists()
    assert (tmp_path / "keep.txt").exists()


def test_custom_ext_dry_run(tmp_path, capsys):
    _make(tmp_path)
    assert main([str(tmp_path), "--ext", ".txt", "--dry-run"]) == 1
    assert (tmp_path / "keep.txt").exists()
