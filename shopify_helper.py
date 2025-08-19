from __future__ import annotations
from fastmcp import FastMCP
from typing import Any, Dict, List, Optional, Tuple
import importlib, inspect, os, re, json, sys
from pathlib import Path

try:
    import ast
    import asttokens
except Exception:
    ast = None
    asttokens = None

mcp = FastMCP(name="shopify-code-helper")

# =============== 환경 설정 ===============
REPO_ROOT = Path(__file__).parent / "shopify_python_api"


# shopify 패키지 실제 설치 경로
def _pkg_root() -> Path:
    shopify = importlib.import_module("shopify")
    pkg_file = Path(inspect.getfile(shopify)).resolve()
    return pkg_file.parent  # .../site-packages/shopify


# 텍스트 읽기 (안전)
def _read_text(p: Path, limit: int = 200_000) -> str:
    try:
        t = p.read_text(encoding="utf-8", errors="ignore")
        if len(t) > limit:
            t = t[:limit] + "\n...[truncated]..."
        return t
    except Exception as e:
        return f"[read error: {e}]"


# =============== 심볼 탐색 유틸 ===============
def _import_symbol(symbol: str):
    """ 'shopify.Product' 같은 점 표기 심볼을 import해 객체 리턴 """
    if not symbol:
        raise ValueError("symbol empty")
    parts = symbol.split(".")
    # 늘려가며 import
    for i in range(len(parts), 0, -1):
        mod_name = ".".join(parts[:i])
        try:
            mod = importlib.import_module(mod_name)
            obj = mod
            for a in parts[i:]:
                obj = getattr(obj, a)
            return obj
        except Exception:
            continue
    # 마지막 시도: 루트만 모듈로
    mod = importlib.import_module(parts[0])
    obj = mod
    for a in parts[1:]:
        obj = getattr(obj, a)
    return obj


def _short_sig(obj) -> str:
    try:
        return str(inspect.signature(obj))
    except Exception:
        return ""


def _kind(obj) -> str:
    if inspect.ismodule(obj): return "module"
    if inspect.isclass(obj):  return "class"
    if inspect.ismethod(obj): return "method"
    if inspect.isfunction(obj): return "function"
    return type(obj).__name__


def _safe_doc(obj) -> str:
    doc = inspect.getdoc(obj) or ""
    return doc[:4000] + (" ...[truncated]..." if len(doc) > 4000 else "")


def _list_members(obj, kind: Optional[str], pattern: Optional[str], limit: int) -> List[Dict[str, Any]]:
    out = []
    for name, member in inspect.getmembers(obj):
        k = _kind(member)
        if kind and k != kind:
            continue
        if pattern and pattern.lower() not in name.lower():
            continue
        item = {"name": name, "kind": k}
        sig = _short_sig(member)
        if sig:
            item["signature"] = sig
        d = _safe_doc(member)
        if d:
            item["doc"] = d[:300]
        out.append(item)
        if len(out) >= limit:
            break
    return out


# =============== 소스 코드 추출 ===============
def _get_source(obj) -> Tuple[str, Optional[str], Optional[Tuple[int, int]]]:
    try:
        src = inspect.getsource(obj)
        file = inspect.getsourcefile(obj) or inspect.getfile(obj)
        lines, start = inspect.getsourcelines(obj)
        return (src, str(Path(file).resolve()), (start, start + len(lines) - 1))
    except Exception:
        # asttokens로 보완 시도
        if asttokens and hasattr(obj, "__name__"):
            try:
                file = inspect.getfile(obj)
                text = Path(file).read_text(encoding="utf-8", errors="ignore")
                atok = asttokens.ASTTokens(text, parse=True)
                for node in ast.walk(atok.tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and getattr(node, "name",
                                                                                                           "") == obj.__name__:
                        start, end = atok.get_text_range(node)
                        return (text[start:end], str(Path(file).resolve()), None)
            except Exception:
                pass
    return ("[source not available]", None, None)


# =============== Grep 유틸 ===============
def _walk_py(dirpath: Path) -> List[Path]:
    return [p for p in dirpath.rglob("*.py") if p.is_file()]


def _grep_dir(root: Path, pattern: str, is_regex: bool, max_hits: int) -> List[Dict[str, Any]]:
    hits: List[Dict[str, Any]] = []
    prog = re.compile(pattern) if is_regex else None
    for file in _walk_py(root):
        text = _read_text(file, limit=500_000)
        for i, line in enumerate(text.splitlines(), 1):
            ok = bool(prog.search(line)) if prog else (pattern.lower() in line.lower())
            if ok:
                preview = line.strip()
                hits.append({"file": str(file), "line": i, "text": preview[:400]})
                if len(hits) >= max_hits:
                    return hits
    return hits


# =============== README/예제 후보 경로 ===============
def _readme_candidates() -> List[Path]:
    cands: List[Path] = []
    pkg = _pkg_root()
    # site-packages 안에 README가 있으면 사용
    for nm in ["README.md", "README.rst", "README.txt"]:
        p = pkg.parent / nm
        if p.exists():
            cands.append(p)
    # 로컬 레포 지정 시
    if REPO_ROOT and REPO_ROOT.exists():
        for nm in ["README.md", "README.rst"]:
            p = REPO_ROOT / nm
            if p.exists():
                cands.append(p)
        # 예제/테스트 폴더
        for sub in ["examples", "example", "tests", "spec", "sample", "samples"]:
            d = REPO_ROOT / sub
            if d.exists():
                cands.extend([p for p in d.rglob("*") if p.suffix in {".py", ".md", ".rst"}])
    return cands


def _search_readmes(q: str, max_hits: int = 20) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for p in _readme_candidates():
        text = _read_text(p, limit=400_000)
        for i, line in enumerate(text.splitlines(), 1):
            if q.lower() in line.lower():
                out.append({"file": str(p), "line": i, "text": line.strip()[:400]})
                if len(out) >= max_hits:
                    return out
    return out


# =============== MCP Tools ===============

@mcp.tool
def lib_info() -> Dict[str, Any]:
    """
    설치된 ShopifyAPI 버전, 패키지 경로, REPO_ROOT(있으면) 정보
    """
    info: Dict[str, Any] = {}
    try:
        import importlib.metadata as md
        info["ShopifyAPI_version"] = md.version("ShopifyAPI")
    except Exception:
        info["ShopifyAPI_version"] = "unknown"
    root = _pkg_root()
    info["site_packages_shopify_path"] = str(root)
    if REPO_ROOT:
        info["REPO_ROOT"] = str(REPO_ROOT)
    return info


@mcp.tool
def doc(symbol: str) -> Dict[str, Any]:
    """
    심볼의 kind/signature/doc/module/qualname
    """
    obj = _import_symbol(symbol)
    return {
        "symbol": symbol,
        "kind": _kind(obj),
        "signature": _short_sig(obj),
        "doc": _safe_doc(obj),
        "module": getattr(obj, "__module__", None),
        "qualname": getattr(obj, "__qualname__", None),
    }


@mcp.tool
def list_members(symbol: str = "shopify", kind: Optional[str] = None, pattern: Optional[str] = None,
                 limit: int = 100) -> Dict[str, Any]:
    """
    모듈/클래스 하위 멤버 탐색
    """
    obj = _import_symbol(symbol)
    return {
        "symbol": symbol,
        "members": _list_members(obj, kind=kind, pattern=pattern, limit=max(1, min(limit, 1000)))
    }


@mcp.tool
def source(symbol: str) -> Dict[str, Any]:
    """
    심볼의 실제 소스 코드 조각 반환 (파일 경로/라인 범위 포함)
    """
    obj = _import_symbol(symbol)
    src, file, lines = _get_source(obj)
    return {"symbol": symbol, "file": file, "lines": lines, "source": src}


@mcp.tool
def grep_library(query: str, regex: bool = False, max_hits: int = 50) -> Dict[str, Any]:
    """
    site-packages의 shopify 패키지 전체에서 문자열/정규식 검색
    """
    root = _pkg_root()
    hits = _grep_dir(root, query, regex, max_hits=max_hits)
    return {"root": str(root), "hits": hits}


@mcp.tool
def grep_repo(query: str, regex: bool = False, max_hits: int = 50) -> Dict[str, Any]:
    """
    (선택) REPO_ROOT 지정 시, 로컬 클론된 공식 레포 전체 검색
    """
    if not REPO_ROOT or not REPO_ROOT.exists():
        return {"error": "REPO_ROOT not set or missing"}
    hits = _grep_dir(REPO_ROOT, query, regex, max_hits=max_hits)
    return {"root": str(REPO_ROOT), "hits": hits}


@mcp.tool
def search_readme(query: str, max_hits: int = 20) -> Dict[str, Any]:
    """
    README/예제/테스트(가능할 때)에서 텍스트 검색
    """
    hits = _search_readmes(query, max_hits=max_hits)
    return {"hits": hits}


@mcp.tool
def recipe(question: str, prefer_graphql: bool = True) -> Dict[str, Any]:
    """
    질문을 받아:
      1) README/예제에서 먼저 관련 라인 찾아 스니펫 후보 생성
      2) 없으면 라이브러리 소스 검색으로 심볼 후보→source/doc 제시
    목표: 하드코딩 스니펫 대신 '근거 기반' 답변을 만들기 위한 재료 제공
    """
    q = question.strip()
    # 1) README/예제에서 먼저 검색
    readme_hits = _search_readmes(q, max_hits=10)
    lib_hits = []
    if not readme_hits:
        # 2) 라이브러리 패키지 내 grep
        lib_hits = _grep_dir(_pkg_root(), q, is_regex=False, max_hits=10)
    return {
        "question": q,
        "prefer_graphql": prefer_graphql,
        "readme_hits": readme_hits,
        "lib_hits": lib_hits,
        "tip": "readme_hits/lib_hits의 파일과 라인을 열어보며 적합한 코드를 뽑아 쓰세요. 필요한 경우 source()/doc()으로 심볼 원본/설명도 확인."
    }


if __name__ == "__main__":
    mcp.run()
