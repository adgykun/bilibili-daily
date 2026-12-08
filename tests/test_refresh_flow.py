# -*- coding: utf-8 -*-
"""test_refresh_flow.py - 续期安全顺序测试（加固 2）。

验证 perform_refresh 的关键顺序：
    refresh → 加密落盘 → 再 confirm
并且落盘失败时【绝不】调用 confirm。
"""
import main


def _client(log, need=True):
    class C:
        def cookie_need_refresh(self):
            log.append("need")
            return (need, 1700000000000)

        def get_refresh_csrf(self, correspond):
            log.append("csrf")
            return "csrf-123"

        def refresh_cookie(self, refresh_csrf, refresh_token):
            log.append("refresh")
            return "COOKIE=new", "NEW-TOKEN"

        def cookie_header(self):
            return "COOKIE=new"

        def confirm_refresh(self, old_token):
            log.append("confirm")
            return True

    return C()


def _store(log, ok=True):
    class S:
        def save(self, creds):
            log.append("save")
            return ok

    return S()


def test_refresh_saves_before_confirm(monkeypatch):
    log = []
    monkeypatch.setattr(main, "gen_correspond_path", lambda ts: "corr")
    did, cookie, token, err = main.perform_refresh(_client(log, True), _store(log, True), "OLD")
    assert did is True
    assert token == "NEW-TOKEN"
    assert err == ""
    # 严格顺序：refresh 先于 save，save 先于 confirm
    assert log.index("refresh") < log.index("save") < log.index("confirm")


def test_no_confirm_when_save_fails(monkeypatch):
    log = []
    monkeypatch.setattr(main, "gen_correspond_path", lambda ts: "corr")
    did, cookie, token, err = main.perform_refresh(_client(log, True), _store(log, False), "OLD")
    assert did is False
    assert err != ""          # 返回落盘失败错误，交由上层 P0
    assert "confirm" not in log  # 落盘失败绝不 confirm


def test_no_refresh_needed():
    class C:
        def cookie_need_refresh(self):
            return (False, 0)

        def cookie_header(self):
            return "COOKIE=orig"

    did, cookie, token, err = main.perform_refresh(C(), None, "KEEP")
    assert did is False and cookie == "COOKIE=orig" and token == "KEEP" and err == ""
