import argparse
import json
import shutil
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from subprocess import TimeoutExpired

from .agents import Ollama, build_draft, inspect_draft, plan_sections, synthesize
from .crossref import search
from .journals import catalogue, lookup
from .materials import load_project
from . import book
from . import reconcile_integrity_v11 as reconciliation


RESEARCH_TOOLS = (
    ("find", "Connected Papers", "https://www.connectedpapers.com/",
     "以一篇相關論文建立關聯圖。記下想讀的題名或 DOI，再用稿證 search 查找候選書目。"),
    ("find", "Scite", "https://scite.ai/",
     "閱讀後續研究如何引用該文。用 DOI 連回出版頁核對書目，另記下支持或質疑主張的原句與頁節。"),
    ("read", "Moonlight AI", "https://www.themoonlight.io/tw",
     "對照原文與譯文。將核讀後的摘要、原文頁節與 DOI 分別填入 references.json 的 reading_note、locator 與 url。"),
    ("write", "CorTeX", "https://cortex.corca.ai/",
     "依投稿會議挑選 LaTeX 範本，核對徵稿公告。若要在稿證編譯，依 README「換投稿版型」調整後交給 build --template。"),
    ("write", "Claude", "https://claude.ai/",
     "選取相鄰兩段並詢問：「從前段推到後段，省略了哪個前提？請引出原句，指出需要補證據的位置。」核對後再修稿。"),
)


def build(input_dir, out, model=None, host="http://127.0.0.1:11434", pdf=False, template=None, allow_remote=False, journal=None):
    from .export import export_all
    from .figures import draw_figures
    project = load_project(input_dir, journal)
    if project.book is not None:
        if project.journal or template is not None:
            raise ValueError("專書和期刊或自訂論文版型請分別輸出。")
        book.resolve(project.book)
    parent = Path(out).resolve()
    if parent.is_relative_to(project.root / "notes"):
        raise ValueError("輸出目錄請設在輸入筆記目錄之外")
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".writing-", dir=parent))
    try:
        client = Ollama(model, host, allow_remote=allow_remote) if model else None
        plan = plan_sections(project, client)
        literature = synthesize(project, client)
        abstract, sections = build_draft(project, plan, literature, client)
        review = inspect_draft(project, plan, abstract, sections, client)
        figures = draw_figures(project, staging / "figures")
        export_all(project, plan, abstract, sections, figures, review, model, staging,
                   Path(template) if template else None, pdf and project.book is None)
        if project.book is not None:
            book.process(staging / "draft.docx", staging, project.book)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        final = parent / (stamp + "-" + uuid.uuid4().hex[:8])
        staging.rename(final)
        return final
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def main(argv=None):
    parser = argparse.ArgumentParser(description="稿證｜從研究筆記編製論文草稿")
    subs = parser.add_subparsers(dest="command", required=True)
    run = subs.add_parser("build", help="整理材料並輸出論文與審查筆記")
    run.add_argument("input", type=Path)
    run.add_argument("-o", "--out", type=Path, default=Path("output"))
    run.add_argument("--model", help="本機 Ollama 已安裝的模型，省略時採離線摘錄")
    run.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    run.add_argument("--allow-remote", action="store_true", help="明確允許將研究材料傳給非本機 Ollama；先確認敏感資訊與主機信任")
    run.add_argument("--pdf", action="store_true", help="以已安裝的 XeLaTeX 編譯 PDF")
    run.add_argument("--template", type=Path, help="自訂 XeLaTeX 檔或含 template.tex 的目錄")
    run.add_argument("--journal", help="投稿刊名或簡稱，可覆寫 project.json 的 journal")
    book.configure(subs.add_parser("book", help="另排專書 DOCX 校樣或檢查印刷 PDF"))
    guide = subs.add_parser("journal", help="依刊名查投稿規範，省略刊名可列出全部期刊")
    guide.add_argument("name", nargs="?", help="刊名、簡稱，或包含投稿目標的短句")
    resources = subs.add_parser("tools", help="依研究階段選用外部工具，並查看如何將結果帶回稿證")
    resources.add_argument("stage", nargs="?", choices=("find", "read", "write"), help="找文獻、讀原文或寫稿")
    find = subs.add_parser("search", help="透過 Crossref 尋找候選文獻")
    find.add_argument("query")
    find.add_argument("--limit", type=int, default=6)
    find.add_argument("-o", "--out", type=Path, help="新 JSON 檔，省略時印到終端機")
    audit = subs.add_parser("review", help="離線審查既有稿件；不改稿、不呼叫模型")
    audit.add_argument("manuscript", type=Path)
    audit.add_argument("--project", type=Path, required=True, help="研究材料目錄")
    audit.add_argument("--protocol", type=Path, help="社科文獻研究程序與投稿核對JSON")
    audit.add_argument("--claims", type=Path, help="主張—來源對照JSON")
    audit.add_argument("-o", "--out", type=Path, default=Path("reviews"))
    audit.add_argument("--journal", help="在審查報告引用指定刊物的投稿規範")
    audit.add_argument("--ledger", type=Path, help="提供 v11 證據清冊，另做七項檢核並建立人工覆核表")
    reconciliation.configure_parser(subs.add_parser("reconcile", help="建立或核對同次審查的 CSV 或 Excel 人工覆核表"))
    args = parser.parse_args(argv)
    try:
        if args.command == "tools":
            for stage, name, url, instructions in RESEARCH_TOOLS:
                if args.stage is None or args.stage == stage:
                    print(f"{name}  {url}\n{instructions}\n")
        elif args.command == "build":
            print(build(args.input, args.out, args.model, args.ollama_url, args.pdf, args.template, args.allow_remote, args.journal))
        elif args.command == "book":
            print(book.standalone(args.source, args.spec, args.out))
        elif args.command == "review":
            from .review import review
            print(review(args.manuscript, args.project, args.out, args.protocol, args.claims,
                         args.journal, ledger=args.ledger))
        elif args.command == "reconcile":
            return reconciliation.execute(args)
        elif args.command == "journal":
            if args.name is None:
                print("\n".join(f"{j.name}（{'、'.join(j.aliases)}）" for j in catalogue()))
            else:
                print(lookup(args.name).markdown(), end="")
        else:
            result = json.dumps(search(args.query, args.limit), ensure_ascii=False, indent=2)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                with args.out.open("x", encoding="utf-8") as f:
                    f.write(result + "\n")
            else:
                print(result)
        return 0
    except (OSError, ValueError, TimeoutExpired, OverflowError) as exc:
        print(f"稿證：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
