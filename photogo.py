"""포토고 (PhotoGo) - 하루 동안 찍은 사진·영상을 분류하고 코멘트를 달아주는 에이전트.

내 PC에서 돌아가는 무료 AI 모델(Ollama)을 사용합니다. API 키·요금이 필요 없습니다.

입력: 클라우드 동기화 폴더(구글 드라이브 / OneDrive / iCloud 등 PC에 동기화된 폴더)
출력: output/<날짜>/
        <분류 폴더들>/      ← 사진·영상 복사본
        베스트컷/           ← 그날의 베스트컷
        메모.txt            ← 한줄 코멘트, 폴더별 설명, 파일별 코멘트

사용법:
    python photogo.py "C:/Users/me/OneDrive/사진" --date today
    python photogo.py ./sample --dry-run      # AI 없이 흐름만 테스트
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps, ImageStat

try:  # 아이폰 HEIC 사진 지원 (선택)
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

DEFAULT_MODEL = "gemma3:4b"
OLLAMA_URL = "http://localhost:11434"
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp"}
THUMB_PX = 768          # AI에 보낼 썸네일 크기 (긴 변)
BEST_DIR = "베스트컷"
MEMO_NAME = "메모.txt"

# 분류 폴더와 "이 폴더에는 어떤 사진이 들어가야 하는지" 설명
CATEGORIES: dict[str, str] = {
    "음식": "식사, 간식, 음료, 카페 메뉴처럼 먹고 마신 것",
    "풍경": "하늘, 자연, 거리, 건물처럼 장소와 경치가 주인공인 사진",
    "인물": "다른 사람이 주인공인 사진, 여럿이 함께 찍은 사진",
    "셀카": "내 얼굴이 중심인 셀카",
    "반려동물": "강아지, 고양이 등 동물이 주인공인 사진",
    "일상": "실내, 물건, 취미 등 소소한 일상의 순간",
    "스크린샷·문서": "화면 캡처, 영수증, 메모, 문서·표지판 촬영 등 기록용 사진",
    "기타": "위 분류에 맞지 않거나 미리보기를 만들 수 없는 파일",
}

# Windows 콘솔에서 한글이 깨지지 않도록
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")


# ──────────────────────────── 데이터 구조 ────────────────────────────

@dataclass
class MediaItem:
    path: Path
    kind: str                   # "photo" | "video"
    taken: datetime
    thumb_b64: str | None = None
    sharpness: float = 0.0      # 선명도 (클수록 선명)
    description: str = ""
    category: str = "기타"
    quality: int = 0            # AI가 매긴 1~10 점수
    comment: str = ""


# ──────────────────────────── 1. 수집 ────────────────────────────

def taken_time(path: Path) -> datetime:
    """촬영 시각: 사진은 EXIF, 영상은 ffprobe, 없으면 파일 수정 시각."""
    ext = path.suffix.lower()
    try:
        if ext in IMAGE_EXT:
            with Image.open(path) as im:
                exif = im.getexif()
                raw = exif.get_ifd(0x8769).get(36867) or exif.get(306)  # DateTimeOriginal / DateTime
                if raw:
                    return datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
        elif ext in VIDEO_EXT and shutil.which("ffprobe"):
            out = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format_tags=creation_time",
                 "-of", "default=nw=1:nk=1", str(path)],
                capture_output=True, text=True, timeout=30,
            ).stdout.strip()
            if out:
                return datetime.fromisoformat(out.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except Exception:
        pass
    return datetime.fromtimestamp(path.stat().st_mtime)


def collect(input_dir: Path, only_date: date | None) -> list[MediaItem]:
    items = []
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        kind = "photo" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else None
        if not kind:
            continue
        t = taken_time(p)
        if only_date and t.date() != only_date:
            continue
        items.append(MediaItem(path=p, kind=kind, taken=t))
    items.sort(key=lambda i: i.taken)
    return items


# ──────────────────────────── 2. 썸네일 · 선명도 ────────────────────────────

LAPLACIAN = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1)


def _prepare(item: MediaItem, im: Image.Image) -> None:
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((THUMB_PX, THUMB_PX))
    # 선명도: 라플라시안 분산 (흔들리거나 흐린 사진일수록 작음)
    item.sharpness = ImageStat.Stat(im.convert("L").filter(LAPLACIAN)).var[0]
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    item.thumb_b64 = base64.standard_b64encode(buf.getvalue()).decode()


def _video_frame(path: Path, seek: str | None) -> bytes:
    cmd = ["ffmpeg", "-v", "quiet"] + (["-ss", seek] if seek else []) + [
        "-i", str(path), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
    return subprocess.run(cmd, capture_output=True, timeout=60).stdout


def make_thumb(item: MediaItem) -> None:
    try:
        if item.kind == "photo":
            with Image.open(item.path) as im:
                _prepare(item, im)
        elif shutil.which("ffmpeg"):
            # 영상 1초 지점(짧으면 첫 프레임)을 대표 이미지로 사용
            out = _video_frame(item.path, "1") or _video_frame(item.path, None)
            if out:
                with Image.open(io.BytesIO(out)) as im:
                    _prepare(item, im)
    except Exception as e:
        print(f"  ! 미리보기 실패: {item.path.name} ({e})")


# ──────────────────────────── 3. 로컬 AI (Ollama) ────────────────────────────

ANALYZE_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "category": {"type": "string", "enum": [c for c in CATEGORIES if c != "기타"]},
        "quality": {"type": "integer"},
        "comment": {"type": "string"},
    },
    "required": ["description", "category", "quality", "comment"],
}

DAY_SCHEMA = {
    "type": "object",
    "properties": {"day_comment": {"type": "string"}},
    "required": ["day_comment"],
}

CATEGORY_GUIDE = "\n".join(f"- {k}: {v}" for k, v in CATEGORIES.items() if k != "기타")


class Ollama:
    def __init__(self, model: str, url: str = OLLAMA_URL) -> None:
        self.model, self.url = model, url.rstrip("/")
        self._check()

    def _post(self, path: str, body: dict, timeout: int = 600) -> dict:
        req = urllib.request.Request(
            self.url + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def _check(self) -> None:
        try:
            with urllib.request.urlopen(self.url + "/api/tags", timeout=5) as r:
                names = [m["name"] for m in json.loads(r.read()).get("models", [])]
        except urllib.error.URLError:
            sys.exit("Ollama가 실행 중이 아닙니다. Ollama 앱을 켜거나 `ollama serve`를 실행하세요.")
        if not any(n == self.model or n == self.model + ":latest" for n in names):
            sys.exit(f"모델 '{self.model}'이 없습니다. 먼저 `ollama pull {self.model}`을 실행하세요.\n"
                     f"설치된 모델: {', '.join(names) or '없음'}")

    def ask(self, prompt: str, schema: dict, image_b64: str | None = None) -> dict:
        msg = {"role": "user", "content": prompt}
        if image_b64:
            msg["images"] = [image_b64]
        res = self._post("/api/chat", {
            "model": self.model,
            "messages": [{"role": "system", "content": SYSTEM}, msg],
            "format": schema,           # JSON 스키마로 출력 형식 고정
            "stream": False,
            "options": {"temperature": 0.4},
        })
        return json.loads(res["message"]["content"])


SYSTEM = (
    "너는 '포토고'라는 사진 정리 비서야. 사용자가 찍은 사진을 보고 무엇이 찍혔는지 파악하고 "
    "분류하고, 따뜻하고 재치 있는 한국어 한줄 코멘트를 달아줘. 모든 답은 한국어로 해."
)


def analyze(ai, item: MediaItem) -> None:
    what = "영상의 한 장면" if item.kind == "video" else "사진"
    prompt = (
        f"이 {what}을 보고 JSON으로 답해줘. ({item.taken:%H:%M}에 촬영)\n"
        "- description: 무엇이 찍혔는지 한 문장\n"
        f"- category: 아래 중 가장 알맞은 하나\n{CATEGORY_GUIDE}\n"
        "- quality: 1~10점. 초점, 구도, 빛, 분위기를 보고 매겨. 흐리거나 실수로 찍힌 사진은 1~3점\n"
        "- comment: 그 순간의 분위기가 느껴지는 20~40자 한국어 한줄 코멘트"
    )
    r = ai.ask(prompt, ANALYZE_SCHEMA, item.thumb_b64)
    item.description = str(r.get("description", "")).strip()
    item.category = r.get("category") if r.get("category") in CATEGORIES else "기타"
    item.quality = max(1, min(10, int(r.get("quality", 5) or 5)))
    item.comment = str(r.get("comment", "")).strip()


def day_comment(ai, items: list[MediaItem], day: date) -> str:
    lines = "\n".join(f"- {it.taken:%H:%M} [{it.category}] {it.description}" for it in items)
    prompt = (
        f"{day:%Y년 %m월 %d일}에 찍은 사진들이야.\n{lines}\n\n"
        "이 날 하루를 요약하는 따뜻한 한국어 한줄 코멘트(day_comment)를 30자 안팎으로 써줘."
    )
    return str(ai.ask(prompt, DAY_SCHEMA).get("day_comment", "")).strip()


class FakeAI:
    """AI 없이 폴더 생성/복사/메모 흐름만 시험해보는 용도."""

    def ask(self, prompt, schema, image_b64=None):
        if schema is DAY_SCHEMA:
            return {"day_comment": "(dry-run) 오늘 하루 요약"}
        return {"description": "(dry-run) 설명", "category": "일상", "quality": 5,
                "comment": "(dry-run) 한줄 코멘트"}


# ──────────────────────────── 4. 베스트컷 ────────────────────────────

def pick_best(items: list[MediaItem], n: int) -> list[tuple[MediaItem, str]]:
    """AI 점수(70%) + 선명도 순위(30%)로 베스트컷을 고름. 스크린샷·영상·미리보기 없는 파일은 제외."""
    cands = [it for it in items
             if it.kind == "photo" and it.thumb_b64 and it.category not in ("스크린샷·문서", "기타")]
    if not cands:
        return []
    by_sharp = sorted(cands, key=lambda it: it.sharpness)
    sharp_rank = {id(it): i / max(1, len(cands) - 1) for i, it in enumerate(by_sharp)}
    sharp_place = {id(it): len(cands) - i for i, it in enumerate(by_sharp)}  # 1 = 가장 선명

    def score(it):
        return 0.7 * it.quality / 10 + 0.3 * sharp_rank[id(it)]

    best = sorted(cands, key=score, reverse=True)[:n]
    out = []
    for it in sorted(best, key=lambda it: it.taken):
        reason = f"AI 점수 {it.quality}/10 · 선명도 {sharp_place[id(it)]}위/{len(cands)}장"
        if it.comment:
            reason += f" — {it.comment}"
        out.append((it, reason))
    return out


# ──────────────────────────── 5. 출력 ────────────────────────────

def copy_unique(src: Path, dst_dir: Path) -> Path:
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    n = 1
    while dst.exists():
        dst = dst_dir / f"{src.stem}_{n}{src.suffix}"
        n += 1
    shutil.copy2(src, dst)
    return dst


def write_output(items: list[MediaItem], best: list[tuple[MediaItem, str]],
                 summary: str, day: date, out_root: Path,
                 folders: dict[str, str] | None = None) -> Path:
    """folders: {폴더 이름: 어떤 사진이 들어가는지}. 생략하면 기본 CATEGORIES."""
    folders = dict(folders or CATEGORIES)
    day_dir = out_root / day.isoformat()
    day_dir.mkdir(parents=True, exist_ok=True)

    grouped: dict[str, list[MediaItem]] = {c: [] for c in folders}
    for it in items:
        grouped.setdefault(it.category, []).append(it)
        folders.setdefault(it.category, "")
        copy_unique(it.path, day_dir / it.category)
    for it, _ in best:
        copy_unique(it.path, day_dir / BEST_DIR)

    n_photo = sum(it.kind == "photo" for it in items)
    L = [
        f"📷 포토고 — {day:%Y년 %m월 %d일}",
        "=" * 40,
        f"오늘의 한줄: {summary}",
        f"사진 {n_photo}장 · 영상 {len(items) - n_photo}개",
        "",
        "■ 폴더 안내",
    ]
    for name, group in grouped.items():
        if group:
            L.append(f"  [{name}] ({len(group)}개) — {folders[name]}")
    L.append(f"  [{BEST_DIR}] ({len(best)}개) — 오늘 가장 잘 나온 사진")
    L += ["", f"■ {BEST_DIR}"]
    for it, reason in best:
        L.append(f"  ★ {it.path.name} — {reason}")
    for name, group in grouped.items():
        if not group:
            continue
        L += ["", f"■ {name}"]
        for it in group:
            icon = "🎬" if it.kind == "video" else "🖼"
            L.append(f"  {icon} {it.taken:%H:%M} {it.path.name} — {it.comment}")
    (day_dir / MEMO_NAME).write_text("\n".join(L) + "\n", encoding="utf-8")
    return day_dir


# ──────────────────────────── 실행 ────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(description="포토고: 하루 사진·영상 분류 + 코멘트 + 베스트컷 (로컬 AI)")
    ap.add_argument("input", type=Path, help="사진/영상이 있는 폴더 (클라우드 동기화 폴더)")
    ap.add_argument("-o", "--output", type=Path, default=Path("output"), help="결과 폴더 (기본: ./output)")
    ap.add_argument("-d", "--date", help="정리할 날짜 YYYY-MM-DD (today 가능, 생략하면 폴더 안 모든 날짜)")
    ap.add_argument("--best", type=int, default=3, help="베스트컷 최대 개수 (기본 3)")
    ap.add_argument("-m", "--model", default=DEFAULT_MODEL, help=f"Ollama 모델 (기본 {DEFAULT_MODEL})")
    ap.add_argument("--dry-run", action="store_true", help="AI 없이 흐름만 테스트")
    args = ap.parse_args()

    if not args.input.is_dir():
        sys.exit(f"입력 폴더가 없습니다: {args.input}")
    only = date.today() if args.date == "today" else date.fromisoformat(args.date) if args.date else None

    ai = FakeAI() if args.dry_run else Ollama(args.model)

    print(f"🔎 사진/영상 찾는 중: {args.input}")
    items = collect(args.input, only)
    if not items:
        sys.exit("해당 조건의 사진/영상이 없습니다.")

    by_day: dict[date, list[MediaItem]] = defaultdict(list)
    for it in items:
        by_day[it.taken.date()].append(it)

    for day, day_items in sorted(by_day.items()):
        print(f"\n📅 {day} — {len(day_items)}개")
        start = time.time()
        for n, it in enumerate(day_items, 1):
            make_thumb(it)
            if not it.thumb_b64:
                it.description, it.comment = "(미리보기를 만들 수 없음)", "미리보기 없이 보관했어요"
                continue
            t = time.time()
            try:
                analyze(ai, it)
            except Exception as e:  # 한 장 실패해도 나머지는 계속
                print(f"  ! 분석 실패: {it.path.name} ({e})")
                it.comment = "분석하지 못했어요"
                continue
            print(f"  🤖 {n}/{len(day_items)} {it.path.name} → [{it.category}] {it.comment}"
                  f"  ({time.time() - t:.0f}초)")
        print("  ✍️  오늘의 한줄 쓰는 중")
        try:
            summary = day_comment(ai, day_items, day)
        except Exception as e:
            print(f"  ! 한줄 요약 실패 ({e})")
            summary = ""
        best = pick_best(day_items, args.best)
        out = write_output(day_items, best, summary, day, args.output)
        print(f"  ✅ 완료 ({time.time() - start:.0f}초): {out.resolve()}")
        print(f"     오늘의 한줄: {summary}")


if __name__ == "__main__":
    main()
