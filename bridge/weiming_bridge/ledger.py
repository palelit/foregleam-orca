"""账本：~/.weiming/ledger.sqlite。

- usage 记录按 id 去重：同一 id 再次出现时 token 总数更大的那条生效（流式写入会多次输出同一条消息）；
  只有总量的旧记录遇到同 id 的拆分记录时，换成拆分记录（移植自 herdr-quota）。
- 保存 token 拆分（输入 / 输出 / 缓存读 / 缓存写），费用在出载荷时按当前价格表计算，补价后自动重算。
- 也存额度、插件给的模型名和价格、插件运行状态、内置扫描器的文件进度、inbox 读取进度。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS records(
    id TEXT PRIMARY KEY, tool TEXT NOT NULL, provider TEXT, model TEXT NOT NULL, ts INTEGER NOT NULL,
    input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0, cache_write INTEGER NOT NULL DEFAULT 0,
    cw1h INTEGER NOT NULL DEFAULT 0, n INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
    cost REAL, currency TEXT, local INTEGER NOT NULL DEFAULT 0, tier TEXT, speed TEXT,
    plugin TEXT, origin TEXT, prior_cost REAL, prior_est INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS records_ts ON records(ts);
CREATE INDEX IF NOT EXISTS records_origin ON records(origin);
CREATE TABLE IF NOT EXISTS quotas(id TEXT, plugin TEXT, read_at INTEGER, data TEXT, PRIMARY KEY(id, plugin));
CREATE TABLE IF NOT EXISTS accounts(tool TEXT, n INTEGER, key TEXT, name TEXT, suggested TEXT,
    PRIMARY KEY(tool, n), UNIQUE(tool, key));
CREATE TABLE IF NOT EXISTS model_names(model TEXT PRIMARY KEY, plugin TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS plugin_prices(model TEXT, plugin TEXT, data TEXT, at INTEGER, PRIMARY KEY(model, plugin));
CREATE TABLE IF NOT EXISTS plugin_runs(plugin TEXT PRIMARY KEY, ok INTEGER, last_run INTEGER, last_ok INTEGER,
    since INTEGER, message TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS scan_files(plugin TEXT, path TEXT, size INTEGER, mtime REAL, offset INTEGER, state TEXT,
    PRIMARY KEY(plugin, path));
CREATE TABLE IF NOT EXISTS inbox_files(path TEXT PRIMARY KEY, size INTEGER, offset INTEGER);
CREATE TABLE IF NOT EXISTS meta(name TEXT PRIMARY KEY, value TEXT);
"""

RECORD_COLUMNS = ("id", "tool", "provider", "model", "ts", "input", "output", "cache_read", "cache_write", "cw1h",
                  "n", "total", "cost", "currency", "local", "tier", "speed", "plugin", "origin", "prior_cost", "prior_est")
_UPDATABLE = [c for c in RECORD_COLUMNS if c != "id"]
UPSERT = f"""
INSERT INTO records({", ".join(RECORD_COLUMNS)}) VALUES({", ".join("?" * len(RECORD_COLUMNS))})
ON CONFLICT(id) DO UPDATE SET {", ".join(f"{c}=excluded.{c}" for c in _UPDATABLE)}
WHERE excluded.total > records.total
   OR (records.n > 0 AND excluded.n = 0 AND excluded.total > 0)
   OR (records.cost IS NULL AND excluded.cost IS NOT NULL AND excluded.total >= records.total)
"""


class Ledger:
    def __init__(self, path: Path | str):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self.lock = threading.RLock()
        self.version = 0  # 每次有数据变化就加一，用来判断要不要重新出载荷
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()

    def close(self) -> None:
        with self.lock:
            self.db.close()

    # ---------------------------------------------------------------- usage

    def add_records(self, recs, plugin: str, origin: str | None = None, commit: bool = True) -> int:
        changed = 0
        with self.lock:
            for rec in recs:
                row = (rec["id"], rec["tool"], rec.get("provider"), rec["model"], rec["ts"], rec["input"], rec["output"],
                       rec["cache_read"], rec["cache_write"], rec.get("cw1h", 0), rec["n"], rec["total"], rec.get("cost"),
                       rec.get("currency"), 1 if rec.get("local") else 0, rec.get("tier"), rec.get("speed"),
                       plugin, origin, rec.get("prior_cost"), 1 if rec.get("prior_est") else 0)
                changed += self.db.execute(UPSERT, row).rowcount
            if commit:
                self.db.commit()
            if changed:
                self.version += 1
        return changed

    def forget_origin(self, plugin: str, origin: str) -> None:
        """内置扫描器发现文件被改写（变短了）：删掉这个文件来的记录，从头重新计。"""
        with self.lock:
            if self.db.execute("DELETE FROM records WHERE plugin=? AND origin=?", (plugin, origin)).rowcount:
                self.version += 1

    def records_since(self, ts_ms: int):
        with self.lock:
            return self.db.execute(f"SELECT {', '.join(RECORD_COLUMNS)} FROM records WHERE ts >= ?", (ts_ms,)).fetchall()

    def all_records(self):
        with self.lock:
            return self.db.execute(f"SELECT {', '.join(RECORD_COLUMNS)} FROM records").fetchall()

    def count_by_plugin(self, since_ms: int) -> dict:
        with self.lock:
            return dict(self.db.execute("SELECT plugin, count(*) FROM records WHERE ts >= ? GROUP BY plugin",
                                        (since_ms,)).fetchall())

    # ---------------------------------------------------------------- 额度 / 模型名 / 价格

    def put_quotas(self, quotas, plugin: str) -> None:
        with self.lock:
            for q in quotas:
                old = self.db.execute("SELECT read_at, data FROM quotas WHERE id=? AND plugin=?", (q["id"], plugin)).fetchone()
                data = json.dumps(q, sort_keys=True, ensure_ascii=False)
                if old and (old[0] > q["readAt"] or old[1] == data):
                    continue
                self.db.execute("INSERT OR REPLACE INTO quotas VALUES(?,?,?,?)", (q["id"], plugin, q["readAt"], data))
                self.version += 1
            self.db.commit()

    def quotas(self):
        with self.lock:
            rows = self.db.execute("SELECT id, plugin, read_at, data FROM quotas").fetchall()
        return [(qid, plugin, json.loads(data)) for qid, plugin, _, data in rows]

    # 多账号（见 accounts.py）。key 是账号标识的摘要，主账号是空字符串；name 是用户在额度桥里起的，suggested 是插件给的

    def place_account(self, tool: str, key: str, suggested: str | None, limit: int) -> int | None:
        """这个账号的编号；没见过就排一个新的（主账号固定是 1）。超过上限返回 None。"""
        with self.lock:
            row = self.db.execute("SELECT n, suggested FROM accounts WHERE tool=? AND key=?", (tool, key)).fetchone()
            if not row:
                if key:
                    # 一条语句里取号并写入：命令行和后台服务同时写也不会撞号
                    self.db.execute("INSERT OR IGNORE INTO accounts(tool, n, key) "
                                    "SELECT ?, COALESCE((SELECT MAX(n) FROM accounts WHERE tool=?), 1) + 1, ? "
                                    "WHERE (SELECT COUNT(*) FROM accounts WHERE tool=?) < ?", (tool, tool, key, tool, limit))
                else:
                    self.db.execute("INSERT OR IGNORE INTO accounts(tool, n, key) VALUES(?, 1, '')", (tool,))
                self.db.commit()
                row = self.db.execute("SELECT n, suggested FROM accounts WHERE tool=? AND key=?", (tool, key)).fetchone()
                if not row:
                    return None
            if suggested and suggested != row[1]:
                self.db.execute("UPDATE accounts SET suggested=? WHERE tool=? AND n=?", (suggested, tool, row[0]))
                self.db.commit()
                self.version += 1
            return row[0]

    def accounts(self) -> dict:
        """{(工具, 编号): 名字或 None}，用户起的优先于插件给的。"""
        with self.lock:
            rows = self.db.execute("SELECT tool, n, COALESCE(name, suggested) FROM accounts").fetchall()
        return {(tool, n): name for tool, n, name in rows}

    def name_account(self, tool: str, n: int, name: str | None) -> None:
        with self.lock:
            if n == 1:
                self.db.execute("INSERT OR IGNORE INTO accounts(tool, n, key) VALUES(?, 1, '')", (tool,))
            self.db.execute("UPDATE accounts SET name=? WHERE tool=? AND n=?", (name, tool, n))
            self.db.commit()
            self.version += 1

    def forget_account(self, tool: str, n: int) -> None:
        with self.lock:
            for qid, plugin, q in self.quotas():
                if q["tool"] == tool and q.get("acct", 1) == n:
                    self.db.execute("DELETE FROM quotas WHERE id=? AND plugin=?", (qid, plugin))
            self.db.execute("DELETE FROM accounts WHERE tool=? AND n=?", (tool, n))
            self.db.commit()
            self.version += 1

    def put_model_names(self, items, plugin: str) -> None:
        with self.lock:
            for item in items:
                data = json.dumps(item, sort_keys=True, ensure_ascii=False)
                old = self.db.execute("SELECT data FROM model_names WHERE model=?", (item["model"],)).fetchone()
                if old and old[0] == data:
                    continue
                self.db.execute("INSERT OR REPLACE INTO model_names VALUES(?,?,?)", (item["model"], plugin, data))
                self.version += 1
            self.db.commit()

    def model_names(self) -> dict:
        with self.lock:
            return {m: json.loads(d) for m, d in self.db.execute("SELECT model, data FROM model_names")}

    def put_prices(self, items, plugin: str, at_ms: int) -> None:
        with self.lock:
            for item in items:
                data = json.dumps(item, sort_keys=True)
                old = self.db.execute("SELECT data FROM plugin_prices WHERE model=? AND plugin=?",
                                      (item["model"], plugin)).fetchone()
                if old and old[0] == data:
                    continue
                self.db.execute("INSERT OR REPLACE INTO plugin_prices VALUES(?,?,?,?)", (item["model"], plugin, data, at_ms))
                self.version += 1
            self.db.commit()

    def plugin_prices(self):
        """[(插件, price 行)]，旧的在前（新的覆盖旧的）。"""
        with self.lock:
            rows = self.db.execute("SELECT plugin, data FROM plugin_prices ORDER BY at, plugin").fetchall()
        return [(p, json.loads(d)) for p, d in rows]

    # ---------------------------------------------------------------- 插件状态

    def plugin_run(self, plugin: str):
        with self.lock:
            return self.db.execute("SELECT ok, last_run, last_ok, since, message, kind FROM plugin_runs WHERE plugin=?",
                                   (plugin,)).fetchone()

    def save_run(self, plugin: str, ok: bool, at_ms: int, since_ms: int | None, message: str, kind: str) -> None:
        with self.lock:
            old = self.plugin_run(plugin)
            last_ok = at_ms if ok else (old[2] if old else None)
            since = since_ms if since_ms is not None else (old[3] if old else None)
            self.db.execute("INSERT OR REPLACE INTO plugin_runs VALUES(?,?,?,?,?,?,?)",
                            (plugin, 1 if ok else 0, at_ms, last_ok, since, message[:300], kind))
            self.db.commit()

    def plugin_runs(self) -> dict:
        with self.lock:
            rows = self.db.execute("SELECT plugin, ok, last_run, last_ok, message, kind FROM plugin_runs").fetchall()
        return {r[0]: {"ok": bool(r[1]), "lastRun": r[2], "lastOk": r[3], "message": r[4], "kind": r[5]} for r in rows}

    def plugin_totals(self) -> dict:
        """每个插件在账本里的累计：用量条数、最新一条的时间（毫秒）、额度项数。
        插件 id 和工具 id 相同时（codex、claude-code…）按工具算：同一次调用可能先由 herdr 历史账本导入，
        记在它名下，但仍是这个工具的用量。"""
        with self.lock:
            usage = self.db.execute("SELECT plugin, COUNT(*), MAX(ts) FROM records GROUP BY plugin").fetchall()
            tools = {t: (n, latest) for t, n, latest in
                     self.db.execute("SELECT tool, COUNT(*), MAX(ts) FROM records GROUP BY tool").fetchall()}
            quotas = self.db.execute("SELECT plugin, COUNT(*) FROM quotas GROUP BY plugin").fetchall()
        out: dict = {}
        for plugin, n, latest in usage:
            out.setdefault(plugin, {}).update(records=n, latest=latest)
        for plugin, entry in out.items():
            if plugin in tools:
                entry["records"], entry["latest"] = tools[plugin]
        for plugin, n in quotas:
            out.setdefault(plugin, {})["quotas"] = n
        return out

    # ---------------------------------------------------------------- 扫描进度

    def file_row(self, plugin: str, path: str):
        with self.lock:
            return self.db.execute("SELECT size, mtime, offset, state FROM scan_files WHERE plugin=? AND path=?",
                                   (plugin, path)).fetchone()

    def commit_file(self, plugin: str, path: str, recs, size, mtime, offset, state, reset: bool = False) -> int:
        """一个文件读完：（必要时先删旧记录）写记录 + 保存进度，同一个事务。"""
        with self.lock:
            try:
                if reset:
                    self.forget_origin(plugin, path)
                changed = self.add_records(recs, plugin, origin=path, commit=False)
                self.db.execute("INSERT OR REPLACE INTO scan_files VALUES(?,?,?,?,?,?)",
                                (plugin, path, size, mtime, offset, json.dumps(state) if state else None))
                self.db.commit()
                return changed
            except BaseException:
                self.db.rollback()
                raise

    def inbox_row(self, path: str):
        with self.lock:
            return self.db.execute("SELECT size, offset FROM inbox_files WHERE path=?", (path,)).fetchone()

    def save_inbox(self, path: str, size: int, offset: int) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO inbox_files VALUES(?,?,?)", (path, size, offset))
            self.db.commit()

    def meta(self, name: str):
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def set_meta(self, name: str, value: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (name, value))
            self.db.commit()
