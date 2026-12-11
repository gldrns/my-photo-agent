"""포토고 (PhotoGo) - 하루 동안 찍은 사진·영상을 분류하고 코멘트를 달아주는 에이전트.

입력: 클라우드 동기화 폴더(구글 드라이브 / OneDrive / iCloud 등 PC에 동기화된 폴더)
출력: output/<날짜>/
        <분류 폴더들>/      ← 사진·영상 복사본
        베스트컷/           ← 그날의 베스트컷
        메모.txt            ← 한줄 코멘트, 폴더별 설명, 파일별 코멘트

사용법:
    python photogo.py "G:/내 드라이브/Camera" --date 2026-12-11
    python photogo.py ./sample --dry-run      # API 호출 없이 흐름만 테스트
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import shutil
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from PIL import Image, ImageOps
from pydantic import BaseModel

try:  # 아이폰 HEIC 사진 지원 (선택)
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

MODEL = "claude-opus-5-5"
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp"}
THUMB_PX = 768          # Claude에 보낼 썸네일 크기 (긴 변)
BATCH_SIZE = 8          # 한 번에 분석할 사진 수
BEST_DIR = "베스트컷"
MEMO_NAME = "메모.txt"

# Windows 콘솔에서 한글이 깨지지 않도록
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


# ──────────────────────────── 데이터 구조 ────────────────────────────

@dataclass
class MediaItem:
    path: Path
    kind: str               # "photo" | "video"
    taken: datetime
    thumb_b64: str | None = None
    # 1단계 분석 결과
    description: str = ""
    category_hint: str = ""
    quality: int = 0
    comment: str = ""
    # 2단계 결과
    folder: str = ""
    extra: dict = field(default_factory=dict)


class ItemAnalysis(BaseModel):
    index: int
    description: str        # 무엇이 찍혔는지 (1~2문장)
    category_hint: str      # 어울리는 분류 (예: 음식, 풍경, 인물, 반려동물, 셀카, 문서/스크린샷)
    quality: int            # 1~10, 사진으로서의 완성도 (초점, 구도, 빛, 감정)
    comment: str            # 한줄 코멘트


class BatchAnalysis(BaseModel):
    items: list[ItemAnalysis]


class FolderPlan(BaseModel):
    name: str               # 폴더 이름 (짧은 한글, 파일명에 쓸 수 있게)
    description: str        # 이 폴더에 어떤 사진이 들어가야 하는지


class Assignment(BaseModel):
    index: int
    folder: str


class BestCut(BaseModel):
    index: int
    reason: str


class DayPlan(BaseModel):
    day_comment: str        # 그날 하루를 요약하는 한줄 코멘트
    folders: list[FolderPlan]
    assignments: list[Assignment]
    best_cuts: list[BestCut]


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


# ──────────────────────────── 2. 썸네일 ────────────────────────────

def _encode(im: Image.Image) -> str:
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((THUMB_PX, THUMB_PX))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return base64.standard_b64encode(buf.getvalue()).decode()


def make_thumb(item: MediaItem) -> None:
    try:
        if item.kind == "photo":
            with Image.open(item.path) as im:
                item.thumb_b64 = _encode(im)
        elif shutil.which("ffmpeg"):
            # 영상 1초 지점의 한 프레임을 대표 이미지로 사용
            out = subprocess.run(
                ["ffmpeg", "-v", "quiet", "-ss", "1", "-i", str(item.path),
                 "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                capture_output=True, timeout=60,
            ).stdout
            if not out:  # 1초보다 짧은 영상
                out = subprocess.run(
                    ["ffmpeg", "-v", "quiet", "-i", str(item.path),
                     "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                    capture_output=True, timeout=60,
                ).stdout
            if out:
                with Image.open(io.BytesIO(out)) as im:
                    item.thumb_b64 = _encode(im)
    except Exception as e:
        print(f"  ! 썸네일 실패: {item.path.name} ({e})")


# ──────────────────────────── 3. Claude 호출 ────────────────────────────

SYSTEM = (
    "너는 '포토고'라는 사진 정리 비서야. 사용자가 하루 동안 찍은 사진과 영상을 보고 "
    "무엇이 찍혔는지 파악하고, 분류하고, 따뜻하고 재치 있는 한국어 한줄 코멘트를 달아줘. "
    "코멘트는 20~40자 정도로 짧게, 그 순간의 분위기가 느껴지게 써."
)


class Claude:
    def __init__(self) -> None:
        import anthropic

        self.client = anthropic.Anthropic()

    def ask(self, content: list | str, schema: type[BaseModel]) -> BaseModel:
        response = self.client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            output_config={
                "effort": "medium",
                "format": {"type": "json_schema", "schema": _strict_schema(schema)},
            },
            # 안전 분류기가 거절하면 서버에서 다른 모델로 자동 재시도
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": content}],
        )
        if response.stop_reason == "refusal":
            raise RuntimeError("Claude가 이 요청을 거절했습니다.")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("응답이 너무 길어 잘렸습니다. BATCH_SIZE를 줄여보세요.")
        text = "".join(b.text for b in response.content if b.type == "text")
        return schema.model_validate_json(text)


def _strict_schema(model: type[BaseModel]) -> dict:
    """pydantic 스키마를 structured outputs 형식(additionalProperties: false)으로 변환."""
    schema = model.model_json_schema()

    def fix(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            node.pop("title", None)
            for v in node.values():
                fix(v)
        elif isinstance(node, list):
            for v in node:
                fix(v)

    fix(schema)
    return schema


def analyze_batch(claude: Claude, batch: list[tuple[int, MediaItem]]) -> None:
    content: list = []
    for idx, item in batch:
        label = f"[{idx}] {item.path.name} ({'영상 대표 프레임' if item.kind == 'video' else '사진'}, {item.taken:%H:%M})"
        content.append({"type": "text", "text": label})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": item.thumb_b64}})
    content.append({"type": "text", "text": (
        "위의 각 사진/영상에 대해 index별로 description, category_hint, quality(1~10), comment를 작성해줘. "
        "흐리거나 실수로 찍힌 사진은 quality를 낮게 줘."
    )})
    result: BatchAnalysis = claude.ask(content, BatchAnalysis)
    by_idx = dict(batch)
    for a in result.items:
        if a.index in by_idx:
            it = by_idx[a.index]
            it.description, it.category_hint = a.description, a.category_hint
            it.quality, it.comment = max(1, min(10, a.quality)), a.comment


def plan_day(claude: Claude, items: list[MediaItem], day: date, max_best: int) -> DayPlan:
    lines = [
        f"[{i}] {it.path.name} | {it.kind} | {it.taken:%H:%M} | 분류힌트: {it.category_hint} | "
        f"품질: {it.quality} | {it.description}"
        for i, it in enumerate(items)
    ]
    prompt = (
        f"{day:%Y년 %m월 %d일}에 찍은 사진/영상 {len(items)}개의 분석 결과야.\n\n"
        + "\n".join(lines)
        + "\n\n다음을 해줘:\n"
        "1. 이 날의 사진에 맞는 분류 폴더를 2~7개 정해줘 (예: 음식, 풍경, 인물, 반려동물, 일상, 스크린샷). "
        "폴더 이름은 짧은 한글로, 파일명에 못 쓰는 문자(\\/:*?\"<>|)는 쓰지 마. "
        f"'{BEST_DIR}'라는 이름은 쓰지 마. 각 폴더에는 어떤 사진이 들어가야 하는지 description을 써줘.\n"
        "2. 모든 index를 정확히 하나의 폴더에 배정해줘.\n"
        f"3. 베스트컷을 최대 {max_best}개 골라 이유를 써줘 (품질과 그날의 의미를 함께 고려).\n"
        "4. 이 날 하루를 요약하는 한줄 코멘트(day_comment)를 써줘."
    )
    return claude.ask(prompt, DayPlan)


# ──────────────────────────── dry-run 용 가짜 분석기 ────────────────────────────

class FakeClaude:
    """API 없이 폴더 생성/복사/메모 흐름만 시험해보는 용도."""

    def ask(self, content, schema):
        if schema is BatchAnalysis:
            idxs = [int(c["text"].split("]")[0][1:]) for c in content if c["type"] == "text" and c["text"].startswith("[")]
            return BatchAnalysis(items=[
                ItemAnalysis(index=i, description="(dry-run) 설명", category_hint="일상", quality=5 + i % 5,
                             comment="(dry-run) 한줄 코멘트") for i in idxs])
        n = sum(1 for line in content.splitlines() if line.startswith("["))
        return DayPlan(
            day_comment="(dry-run) 오늘 하루 요약",
            folders=[FolderPlan(name="일상", description="일상 사진"), FolderPlan(name="영상", description="영상")],
            assignments=[Assignment(index=i, folder="일상") for i in range(n)],
            best_cuts=[BestCut(index=0, reason="(dry-run) 첫 사진")] if n else [],
        )


# ──────────────────────────── 4. 출력 ────────────────────────────

BAD_CHARS = '\\/:*?"<>|'


def safe_name(name: str) -> str:
    cleaned = "".join("_" if c in BAD_CHARS else c for c in name).strip(" .")
    return cleaned or "기타"


def copy_unique(src: Path, dst_dir: Path) -> Path:
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    n = 1
    while dst.exists():
        dst = dst_dir / f"{src.stem}_{n}{src.suffix}"
        n += 1
    shutil.copy2(src, dst)
    return dst


def write_output(items: list[MediaItem], plan: DayPlan, day: date, out_root: Path) -> Path:
    day_dir = out_root / day.isoformat()
    day_dir.mkdir(parents=True, exist_ok=True)

    folder_desc = {safe_name(f.name): f.description for f in plan.folders}
    for a in plan.assignments:
        if 0 <= a.index < len(items):
            items[a.index].folder = safe_name(a.folder)
    for it in items:  # 배정이 빠진 파일 처리
        if not it.folder:
            it.folder = "기타"
            folder_desc.setdefault("기타", "분류되지 않은 사진")
        folder_desc.setdefault(it.folder, "")

    grouped: dict[str, list[MediaItem]] = defaultdict(list)
    for it in items:
        copy_unique(it.path, day_dir / it.folder)
        grouped[it.folder].append(it)

    best = [b for b in plan.best_cuts if 0 <= b.index < len(items)]
    for b in best:
        copy_unique(items[b.index].path, day_dir / BEST_DIR)

    # 메모장 작성
    n_photo = sum(it.kind == "photo" for it in items)
    L = [
        f"📷 포토고 — {day:%Y년 %m월 %d일}",
        "=" * 40,
        f"오늘의 한줄: {plan.day_comment}",
        f"사진 {n_photo}장 · 영상 {len(items) - n_photo}개",
        "",
        "■ 폴더 안내",
    ]
    for name, desc in folder_desc.items():
        if grouped.get(name):
            L.append(f"  [{name}] ({len(grouped[name])}개) — {desc}")
    L.append(f"  [{BEST_DIR}] ({len(best)}개) — 오늘 가장 잘 나온 사진")
    L += ["", f"■ {BEST_DIR}"]
    for b in best:
        L.append(f"  ★ {items[b.index].path.name} — {b.reason}")
    for name, group in grouped.items():
        L += ["", f"■ {name}"]
        for it in group:
            icon = "🎬" if it.kind == "video" else "🖼"
            L.append(f"  {icon} {it.taken:%H:%M} {it.path.name} — {it.comment}")
    (day_dir / MEMO_NAME).write_text("\n".join(L) + "\n", encoding="utf-8")
    return day_dir


# ──────────────────────────── 실행 ────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(description="포토고: 하루 사진·영상 분류 + 코멘트 + 베스트컷")
    ap.add_argument("input", type=Path, help="사진/영상이 있는 폴더 (클라우드 동기화 폴더)")
    ap.add_argument("-o", "--output", type=Path, default=Path("output"), help="결과 폴더 (기본: ./output)")
    ap.add_argument("-d", "--date", help="정리할 날짜 YYYY-MM-DD (today 가능, 생략하면 폴더 안 모든 날짜)")
    ap.add_argument("--best", type=int, default=3, help="베스트컷 최대 개수 (기본 3)")
    ap.add_argument("--dry-run", action="store_true", help="Claude API 없이 흐름만 테스트")
    args = ap.parse_args()

    if not args.input.is_dir():
        sys.exit(f"입력 폴더가 없습니다: {args.input}")
    only = date.today() if args.date == "today" else date.fromisoformat(args.date) if args.date else None

    print(f"🔎 사진/영상 찾는 중: {args.input}")
    items = collect(args.input, only)
    if not items:
        sys.exit("해당 조건의 사진/영상이 없습니다.")

    by_day: dict[date, list[MediaItem]] = defaultdict(list)
    for it in items:
        by_day[it.taken.date()].append(it)

    claude = FakeClaude() if args.dry_run else Claude()
    for day, day_items in sorted(by_day.items()):
        print(f"\n📅 {day} — {len(day_items)}개")
        for it in day_items:
            make_thumb(it)
        usable = [(i, it) for i, it in enumerate(day_items) if it.thumb_b64]
        for s in range(0, len(usable), BATCH_SIZE):
            batch = usable[s:s + BATCH_SIZE]
            print(f"  🤖 분석 중 {s + 1}~{s + len(batch)} / {len(usable)}")
            analyze_batch(claude, batch)
        for it in day_items:
            if not it.thumb_b64:  # 썸네일을 못 만든 파일
                it.category_hint = "영상" if it.kind == "video" else "기타"
                it.description = "(미리보기를 만들 수 없음)"
                it.comment = "미리보기 없이 보관했어요"
        print("  🗂  폴더 구성 · 베스트컷 선정 중")
        plan = plan_day(claude, day_items, day, args.best)
        out = write_output(day_items, plan, day, args.output)
        print(f"  ✅ 완료: {out.resolve()}")
        print(f"     오늘의 한줄: {plan.day_comment}")


if __name__ == "__main__":
    main()
