"""포토고 - Claude Code용 도우미 (API 키 불필요, Claude Pro로 동작).

Claude Code의 /photogo 스킬이 이 스크립트를 실행합니다.
  1. config  : 정리할 사진 폴더 · 결과 폴더 저장 (data/설정.json)
  2. prepare : 새 사진을 찾아 9장씩 모음 이미지(시트)를 만듦 → Claude가 보고 plan.json 작성
  3. apply   : plan.json대로 날짜 폴더 · 분류 폴더 · 베스트컷 · 메모.txt 생성

사용법:
  python photogo_claude.py config --input "D:/사진" [--output "D:/포토고"] [--best 3]
  python photogo_claude.py show
  python photogo_claude.py prepare [--date YYYY-MM-DD|today|all]
  python photogo_claude.py apply
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import shutil
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from photogo import BEST_DIR, MEMO_NAME, MediaItem, collect, make_thumb, write_output

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RUN = DATA / ".run"
CONFIG = DATA / "설정.json"
ITEMS = RUN / "items.json"
PLAN = RUN / "plan.json"

CELL = 400          # 시트 한 칸 크기(px)
COLS = ROWS = 3     # 시트당 9장
LABEL_H = 44
BAD_CHARS = '\\/:*?"<>|'


# ──────────────────────────── 공통 ────────────────────────────

def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_config() -> dict:
    if not CONFIG.exists():
        print("설정이 없습니다. 먼저 config로 사진 폴더를 정하세요.")
        sys.exit(2)
    return load_json(CONFIG)


def safe_name(name: str) -> str:
    cleaned = "".join("_" if c in BAD_CHARS else c for c in str(name)).strip(" .")
    return cleaned or "기타"


def font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # 오래된 Pillow
        return ImageFont.load_default()


# ──────────────────────────── config / show ────────────────────────────

def cmd_config(args) -> None:
    old = load_json(CONFIG) if CONFIG.exists() else {}
    inp = Path(args.input).expanduser().resolve() if args.input else Path(old.get("input_dir", ""))
    if not args.input and not old:
        sys.exit("--input이 필요합니다.")
    if not inp.is_dir():
        sys.exit(f"사진 폴더가 없습니다: {inp}")
    out = (Path(args.output).expanduser().resolve() if args.output
           else Path(old["output_dir"]) if old.get("output_dir")
           else inp.parent / f"{inp.name}_포토고")
    cfg = {"input_dir": str(inp), "output_dir": str(out),
           "best": args.best if args.best is not None else old.get("best", 3)}
    save_json(CONFIG, cfg)
    print("설정 저장 완료")
    cmd_show(None)


def cmd_show(_args) -> None:
    cfg = load_config()
    print(f"  사진 폴더 : {cfg['input_dir']}")
    print(f"  결과 폴더 : {cfg['output_dir']}")
    print(f"  베스트컷  : 최대 {cfg['best']}장")


# ──────────────────────────── prepare ────────────────────────────

def make_sheet(cells: list[tuple[int, MediaItem]], path: Path) -> None:
    sheet = Image.new("RGB", (COLS * CELL, ROWS * CELL), "white")
    draw = ImageDraw.Draw(sheet)
    f = font(26)
    for pos, (idx, it) in enumerate(cells):
        x, y = (pos % COLS) * CELL, (pos // COLS) * CELL
        with Image.open(io.BytesIO(base64.standard_b64decode(it.thumb_b64))) as im:
            im = im.copy()
        im.thumbnail((CELL - 8, CELL - LABEL_H - 8))
        sheet.paste(im, (x + (CELL - im.width) // 2, y + LABEL_H + (CELL - LABEL_H - im.height) // 2))
        label = f"#{idx}  {it.taken:%H:%M}" + ("  VIDEO" if it.kind == "video" else "")
        draw.rectangle([x, y, x + CELL - 1, y + LABEL_H - 4], fill=(30, 30, 30))
        draw.text((x + 10, y + 7), label, fill="white", font=f)
        draw.rectangle([x, y, x + CELL - 1, y + CELL - 1], outline=(200, 200, 200), width=2)
    sheet.save(path, "JPEG", quality=85)


def done_dates(out_dir: Path) -> set[str]:
    if not out_dir.is_dir():
        return set()
    return {p.name for p in out_dir.iterdir() if (p / MEMO_NAME).exists()}


def cmd_prepare(args) -> None:
    cfg = load_config()
    inp, out = Path(cfg["input_dir"]), Path(cfg["output_dir"])
    if not inp.is_dir():
        sys.exit(f"사진 폴더가 없습니다: {inp}")

    want = args.date or "new"
    only = None
    if want == "today":
        only = date.today()
    elif want not in ("new", "all"):
        only = date.fromisoformat(want)

    items = collect(inp, only)
    if want == "new":  # 이미 정리한 날짜는 건너뜀
        skip = done_dates(out)
        items = [it for it in items if it.taken.date().isoformat() not in skip]

    if RUN.exists():
        shutil.rmtree(RUN)
    (RUN / "sheets").mkdir(parents=True)
    (RUN / "thumbs").mkdir(parents=True)

    if not items:
        save_json(ITEMS, {"config": cfg, "items": []})
        print("정리할 새 사진이 없습니다." + (" (이미 정리한 날짜는 건너뜀. 다시 하려면 --date 지정)" if want == "new" else ""))
        return

    by_day: dict[str, list[MediaItem]] = defaultdict(list)
    for it in items:
        by_day[it.taken.date().isoformat()].append(it)

    records, idx = [], 0
    print(f"사진 폴더: {inp}")
    for day, day_items in sorted(by_day.items()):
        with_preview = []
        for it in day_items:
            make_thumb(it)
            rec = {"index": idx, "date": day, "time": f"{it.taken:%H:%M}", "file": it.path.name,
                   "path": str(it.path), "kind": it.kind, "preview": bool(it.thumb_b64)}
            if it.thumb_b64:
                thumb = RUN / "thumbs" / f"{idx:04d}.jpg"
                thumb.write_bytes(base64.standard_b64decode(it.thumb_b64))
                rec["thumb"] = str(thumb)
                with_preview.append((idx, it, rec))
            records.append(rec)
            idx += 1
        # 선명도 순위 (1 = 그날 가장 선명). 흐린 사진 판단에 참고
        ranked = sorted(with_preview, key=lambda t: t[1].sharpness, reverse=True)
        for place, (_, _, rec) in enumerate(ranked, 1):
            rec["sharpness_rank"] = f"{place}/{len(ranked)}"
        sheets = []
        for s in range(0, len(with_preview), COLS * ROWS):
            chunk = with_preview[s:s + COLS * ROWS]
            path = RUN / "sheets" / f"{day}_{len(sheets) + 1:02d}.jpg"
            make_sheet([(i, it) for i, it, _ in chunk], path)
            sheets.append(path)
        no_prev = len(day_items) - len(with_preview)
        print(f"\n📅 {day} — {len(day_items)}개 (index {records[-len(day_items)]['index']}~{idx - 1})"
              + (f", 미리보기 없음 {no_prev}개" if no_prev else ""))
        for p in sheets:
            print(f"  시트: {p}")

    save_json(ITEMS, {"config": cfg, "items": records})
    print(f"\n목록: {ITEMS}")
    print(f"계획 파일을 여기에 쓰세요: {PLAN}")


# ──────────────────────────── apply ────────────────────────────

def cmd_apply(_args) -> None:
    if not ITEMS.exists():
        sys.exit("먼저 prepare를 실행하세요.")
    if not PLAN.exists():
        sys.exit(f"계획 파일이 없습니다: {PLAN}")
    meta = load_json(ITEMS)
    cfg, records = meta["config"], meta["items"]
    plan = load_json(PLAN)
    out_root = Path(cfg["output_dir"])

    for day_plan in plan.get("days", []):
        day = day_plan["date"]
        recs = [r for r in records if r["date"] == day]
        if not recs:
            print(f"! {day}: 목록에 없는 날짜라 건너뜀")
            continue
        folders = {safe_name(f["name"]): f.get("description", "") for f in day_plan.get("folders", [])}
        folders.pop(BEST_DIR, None)

        items: dict[int, MediaItem] = {}
        for r in recs:
            items[r["index"]] = MediaItem(path=Path(r["path"]), kind=r["kind"],
                                          taken=datetime.fromisoformat(f"{day}T{r['time']}"), category="기타")
        assigned = set()
        for a in day_plan.get("items", []):
            it = items.get(a.get("index"))
            if it is None:
                continue
            assigned.add(a["index"])
            it.category = safe_name(a.get("folder", "기타"))
            if it.category == BEST_DIR:
                it.category = "기타"
            it.comment = str(a.get("comment", "")).strip()
        missing = [i for i in items if i not in assigned]
        if missing:
            folders.setdefault("기타", "분류되지 않은 사진")
            print(f"! {day}: 계획에 빠진 파일 {len(missing)}개 → 기타")

        best = []
        for b in day_plan.get("best_cuts", [])[: cfg.get("best", 3)]:
            if b.get("index") in items:
                best.append((items[b["index"]], str(b.get("reason", "")).strip()))

        day_dir = out_root / day
        if (day_dir / MEMO_NAME).exists():  # 다시 정리하는 날짜: 포토고가 만든 이전 결과를 지움
            shutil.rmtree(day_dir)
        ordered = sorted(items.values(), key=lambda it: it.taken)
        out = write_output(ordered, best, str(day_plan.get("day_comment", "")).strip(),
                           date.fromisoformat(day), out_root, folders)
        counts = defaultdict(int)
        for it in ordered:
            counts[it.category] += 1
        print(f"✅ {day}: {len(ordered)}개 정리 → {out}")
        print("   " + " · ".join(f"{k} {v}" for k, v in counts.items()) + f" · {BEST_DIR} {len(best)}")
        print(f"   메모: {out / MEMO_NAME}")


def main() -> None:
    ap = argparse.ArgumentParser(description="포토고 Claude Code 도우미")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("config", help="사진 폴더/결과 폴더 저장")
    c.add_argument("--input")
    c.add_argument("--output")
    c.add_argument("--best", type=int)
    sub.add_parser("show", help="현재 설정 보기")
    p = sub.add_parser("prepare", help="새 사진 찾기 + 시트 만들기")
    p.add_argument("--date", help="YYYY-MM-DD, today, all (기본: 아직 정리 안 한 날짜만)")
    sub.add_parser("apply", help="plan.json대로 정리")
    args = ap.parse_args()
    {"config": cmd_config, "show": cmd_show, "prepare": cmd_prepare, "apply": cmd_apply}[args.cmd](args)


if __name__ == "__main__":
    main()
