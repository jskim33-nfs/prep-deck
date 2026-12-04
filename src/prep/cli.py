"""PREP 운영 명령.

  python -m prep.cli key init                       # 최초 1회: PREP 마스터 키 (샅샅 키와 별개)
  python -m prep.cli key backup --out F:\\prep-key.json
  python -m prep.cli user add <이름> [--admin]       # 계정 (사전 발급)
  python -m prep.cli user list | passwd | disable | enable <이름>
  python -m prep.cli serve                          # 웹 (루프백 127.0.0.1:PREP_PORT)
  python -m prep.cli collect                        # 주기 수집 한 번 (서버는 30분마다)

출력에는 덱 내용·개요를 찍지 않는다.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from satsat.security import auth
from satsat.security.keys import KeyStoreError, export_key_backup

from prep.config import ConfigError, load_settings
from prep.store import key_provider, open_store


def _ask_password() -> str:
    first = getpass.getpass(f"비밀번호({auth.MIN_PASSWORD}자 이상): ")
    if first != getpass.getpass("한 번 더 입력: "):
        sys.exit("비밀번호가 서로 다릅니다.")
    return first


def cmd_key(args: argparse.Namespace) -> None:
    if args.key_cmd == "init":
        existing = key_provider()._read()
        key_provider(create=True).master_key()
        made = "새 마스터 키를 만들었습니다. 바로 backup 하세요."
        print("이미 키가 있습니다." if existing else made)
    else:
        first = getpass.getpass("백업 비밀번호(12자 이상): ")
        if len(first) < 12 or first != getpass.getpass("한 번 더 입력: "):
            sys.exit("비밀번호가 짧거나 서로 다릅니다.")
        export_key_backup(key_provider().master_key(), first, args.out)
        print(f"백업 완료: {args.out} — PC 밖에 보관하세요.")


def cmd_user(args: argparse.Namespace) -> None:
    conn = open_store(load_settings()).connect()
    auth.ensure_schema(conn)
    try:
        if args.user_cmd == "add":
            auth.add_user(conn, args.name, _ask_password(), admin=args.admin)
            print(f"계정을 만들었습니다{' (관리자)' if args.admin else ''}.")
        elif args.user_cmd == "passwd":
            auth.set_password(conn, args.name, _ask_password())
            print("비밀번호를 바꿨습니다. 기존 로그인은 끊겼습니다.")
        elif args.user_cmd in ("disable", "enable"):
            auth.set_disabled(conn, args.name, args.user_cmd == "disable")
            print("바꿨습니다.")
        else:
            for name, admin, disabled in conn.execute(
                "SELECT username, is_admin, disabled FROM users ORDER BY username"
            ):
                print(f"{name}{' 관리자' if admin else ''}{' (사용 중지)' if disabled else ''}")
    except ValueError as e:
        sys.exit(str(e))
    finally:
        conn.close()


def cmd_serve() -> None:
    import uvicorn

    settings = load_settings()
    from prep.web.app import build_context, create_app

    app = create_app(build_context(settings))
    # 루프백에만 묶는다 — 밖에서는 Tailscale Funnel이 TLS를 끝내고 넘겨준다 (SECURITY 5절)
    uvicorn.run(app, host="127.0.0.1", port=settings.port, proxy_headers=False, access_log=False)


def cmd_collect() -> None:
    from prep.sources.live import ExternalSources
    from prep.sources.local import LocalExternal
    from prep.store import open_store

    settings = load_settings()
    local = LocalExternal(open_store(settings), retention_days=settings.retention_days)
    src = ExternalSources(settings.external_sources, settings.external_keys, local=local)
    if not src.collect_sources():
        sys.exit("수집할 출처가 없습니다 (PREP_EXTERNAL_SOURCES·키 확인).")
    for name, n in src.collect_all().items():
        print(f"{name}: {'실패' if n < 0 else f'새 자료 {n}건'}")
    local.purge_expired()
    local.close()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="prep", description="PREP 회의 사전 준비 — 운영 명령")
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("key", help="마스터 키")
    ksub = k.add_subparsers(dest="key_cmd", required=True)
    ksub.add_parser("init")
    kb = ksub.add_parser("backup")
    kb.add_argument("--out", type=Path, required=True)
    u = sub.add_parser("user", help="계정 관리 (사전 발급)")
    usub = u.add_subparsers(dest="user_cmd", required=True)
    ua = usub.add_parser("add")
    ua.add_argument("name")
    ua.add_argument("--admin", action="store_true")
    for name in ("passwd", "disable", "enable"):
        usub.add_parser(name).add_argument("name")
    usub.add_parser("list")
    sub.add_parser("serve", help="웹 서버 (루프백)")
    sub.add_parser("collect", help="주기 수집형 외부 자료 한 번 받기")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "key":
            cmd_key(args)
        elif args.cmd == "serve":
            cmd_serve()
        elif args.cmd == "collect":
            cmd_collect()
        else:
            cmd_user(args)
    except (ConfigError, KeyStoreError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
