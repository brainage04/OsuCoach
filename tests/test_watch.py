import os
import shutil
import time

import pytest

from osu_coach.__main__ import watch
from osu_coach.store import connect


def test_busy_snapshot_is_retried_on_next_poll(tmp_path, monkeypatch, capsys):
    live = tmp_path / "client.realm"
    live.write_bytes(b"before")
    db = connect(tmp_path / "activity.db")
    copy = shutil.copyfile
    snapshots = []

    def copy_during_write(source, target):
        copy(source, target)
        snapshots.append(target.read_bytes())
        time.sleep(0.01)
        live.write_bytes(b"after")
        os.utime(live, (0, 0))

    class EndPolls(Exception):
        pass

    sleep = time.sleep
    polls = 0

    def advance_clock(seconds):
        nonlocal polls
        if seconds < 1:
            return sleep(seconds)
        polls += 1
        if polls == 2:
            raise EndPolls

    monkeypatch.setattr(shutil, "copyfile", copy_during_write)
    monkeypatch.setattr(time, "sleep", advance_clock)
    with pytest.raises(EndPolls):
        watch(db, tmp_path, None)
    assert snapshots == [b"before", b"after"]
    assert "Realm changed during snapshot" in capsys.readouterr().err
