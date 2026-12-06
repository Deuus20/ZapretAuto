"""Runner: какой winws считается своим и добивается при остановке."""
from app import runner


def test_same_file_compares_files_not_strings(tmp_path):
    """Короткий путь 8.3 или другой регистр - тот же файл; другой файл - нет."""
    exe = tmp_path / "winws.exe"
    exe.write_bytes(b"x")
    other = tmp_path / "other.exe"
    other.write_bytes(b"y")
    assert runner._same_file(str(exe), exe)
    assert runner._same_file(str(exe).upper(), exe)  # регистр не важен
    assert not runner._same_file(str(other), exe)
    assert not runner._same_file(str(exe), tmp_path / "missing.exe")  # файла нет: сравниваем строки


def test_kill_strays_only_matches_the_engine_exe(tmp_path, monkeypatch):
    """winws из другой папки не наш: kill_strays снимает только exe выбранного движка."""
    class Proc:
        def __init__(self, name, exe, killed):
            self.info = {"name": name}
            self._exe = exe
            self._killed = killed

        def exe(self):
            return str(self._exe)

        def kill(self):
            self._killed.append(self._exe)

        def wait(self, timeout=None):
            pass

    ours = tmp_path / "winws2.exe"
    ours.write_bytes(b"x")
    foreign = tmp_path / "foreign" / "winws2.exe"
    foreign.parent.mkdir()
    foreign.write_bytes(b"x")
    killed: list = []
    procs = [Proc("winws2.exe", ours, killed), Proc("winws2.exe", foreign, killed)]
    monkeypatch.setattr(runner.psutil, "process_iter", lambda fields: procs)
    runner.kill_strays(ours)
    assert killed == [ours]  # чужой exe не тронут
