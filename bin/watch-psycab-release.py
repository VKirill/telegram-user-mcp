#!/usr/bin/env python3
"""Silent poller for psycab.pro release milestones:
1. Victoria pressing /start in @psycab_leads_bot (via Bot API getUpdates)
2. New or updated Pull Requests in VKirill/psycab-platform

Prints nothing and exits 0 when there is no new event.
Wakes BB thread thr_cpuafpzktf via `bb thread tell --mode queue` on any new milestone.
"""
import json
import os
import subprocess
import urllib.request
from pathlib import Path

STATE_PATH = Path("/Users/vechkasov/.bb-machines/bb.vechkasov.pro/thread-storage/thr_cpuafpzktf/release-watcher-state.json")
NODE_BIN = "/opt/homebrew/bin/node"
BB_BIN = "/Users/vechkasov/.bb-machines/bb.vechkasov.pro/npm/lib/node_modules/bb-app/host-daemon/dist/bb"
GH_BIN = "/opt/homebrew/bin/gh"
THREAD_ID = "thr_cpuafpzktf"
VIKA_USER_ID = 555898872

BASE_ENV = {
    "HOME": "/Users/vechkasov",
    "USER": "vechkasov",
    "BB_DATA_DIR": "/Users/vechkasov/.bb-machines/bb.vechkasov.pro",
    "BB_SERVER_URL": "https://bb.vechkasov.pro",
    "PATH": "/opt/homebrew/bin:/Users/vechkasov/.local/bin:/usr/local/bin:/usr/bin:/bin",
}


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"vika_started": False, "last_update_id": 0, "seen_prs": {}}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def get_bot_token() -> str:
    res = subprocess.run(
        [NODE_BIN, BB_BIN, "env-catalog", "get", "PSYCAB_LEAD_TG_BOT_TOKEN", "--raw"],
        env=BASE_ENV,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if res.returncode != 0:
        return ""
    return res.stdout.strip()


def check_bot_start(state: dict) -> list[str]:
    if state.get("vika_started"):
        return []
    token = get_bot_token()
    if not token:
        return []
    offset = int(state.get("last_update_id", 0)) + 1
    url = f"https://api.telegram.org/bot{token}/getUpdates?timeout=0&offset={offset}"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []
    if not data.get("ok"):
        return []
    events: list[str] = []
    for upd in data.get("result", []):
        uid = int(upd.get("update_id", 0))
        if uid > state.get("last_update_id", 0):
            state["last_update_id"] = uid
        msg = upd.get("message") or upd.get("edited_message") or {}
        sender = (msg.get("from") or {}).get("id")
        chat = (msg.get("chat") or {}).get("id")
        if sender == VIKA_USER_ID or chat == VIKA_USER_ID:
            state["vika_started"] = True
            events.append(
                f"Виктория (id={VIKA_USER_ID}) нажала Start в боте @psycab_leads_bot (chat_id={chat})! "
                "Можно сразу проверить отправку/сообщить Мураду, что бот активирован и можно тестировать /api/lead на dev.psycab.pro."
            )
    return events


def check_prs(state: dict) -> list[str]:
    res = subprocess.run(
        [
            GH_BIN,
            "pr",
            "list",
            "--repo",
            "VKirill/psycab-platform",
            "--state",
            "open",
            "--json",
            "number,title,headRefName,headRefOid,updatedAt,url",
        ],
        env=BASE_ENV,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if res.returncode != 0:
        return []
    try:
        prs = json.loads(res.stdout)
    except Exception:
        return []

    seen = state.setdefault("seen_prs", {})
    events: list[str] = []
    for pr in prs:
        num = str(pr["number"])
        oid = pr.get("headRefOid", "")
        if seen.get(num) != oid:
            seen[num] = oid
            events.append(
                f"Открыт/обновлён PR #{num} в VKirill/psycab-platform: \"{pr.get('title')}\" "
                f"(ветка {pr.get('headRefName')}, коммит {oid[:7]}, {pr.get('url')}). "
                "Проведи полное ревью, проверь dev.psycab.pro и согласование с Викой, затем мерж и выкладка на прод."
            )
    return events


def wake_thread(events: list[str]) -> None:
    body = (
        "[Release watcher: psycab.pro]\n"
        + "\n".join(f"- {e}" for e in events)
        + "\n\nДействуй автономно по поручению Кирилла: доведи релиз до полного продакшена, координируй Мурада и Вику, "
          "и отправь короткую сводку Кириллу в секретаря (alert-secretary-psycab) по важным вехам."
    )
    subprocess.run(
        [NODE_BIN, BB_BIN, "thread", "tell", THREAD_ID, "--mode", "queue", "--message-file", "-"],
        input=body,
        env=BASE_ENV,
        text=True,
        timeout=30,
        check=True,
    )


def main() -> int:
    state = load_state()
    events = []
    events.extend(check_bot_start(state))
    events.extend(check_prs(state))
    save_state(state)
    if events:
        wake_thread(events)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
