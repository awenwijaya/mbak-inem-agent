"""View and delete Mbak Inem's long-term memory from the command line.

  .venv/bin/python -m inem.memory list
  .venv/bin/python -m inem.memory search udang
  .venv/bin/python -m inem.memory delete 3 [4 5]
  .venv/bin/python -m inem.memory clear
  .venv/bin/python -m inem.memory export > memories.json
"""
import argparse
import json
import sys

from ..config import expand, load_config
from .store import MemoryStore


def main():
    ap = argparse.ArgumentParser(prog="inem.memory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("export")
    sub.add_parser("clear")
    s = sub.add_parser("search")
    s.add_argument("query", nargs="+")
    d = sub.add_parser("delete")
    d.add_argument("ids", nargs="+", type=int)
    a = ap.parse_args()
    store = MemoryStore(expand(load_config().memory.db_path))

    if a.cmd in ("list", "search"):
        mems = store.all() if a.cmd == "list" else store.search(" ".join(a.query), 50)
        for m in mems:
            print(f"#{m.id:<4} {m.updated_at[:16]}  [{m.source}]  {m.content}")
        print(f"({len(mems)} ingatan)")
    elif a.cmd == "export":
        json.dump([m.__dict__ for m in store.all()], sys.stdout, ensure_ascii=False, indent=1)
    elif a.cmd == "delete":
        for i in a.ids:
            m = store.get(i)
            print(f"#{i}: {m.content if m else '(tidak ada)'}")
        if input("Ingatan ini akan terhapus permanen, lanjut? (ketik 'ya, lanjut') ").strip().lower() in ("ya, lanjut", "ya lanjut"):
            print(f"{store.delete(a.ids)} ingatan dihapus.")
        else:
            print("Batal.")
    elif a.cmd == "clear":
        if input(f"SEMUA {store.count()} ingatan akan terhapus permanen, lanjut? (ketik 'ya, lanjut') ").strip().lower() \
                in ("ya, lanjut", "ya lanjut"):
            print(f"{store.clear()} ingatan dihapus.")
        else:
            print("Batal.")


if __name__ == "__main__":
    main()
