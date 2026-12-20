"""jamdict 사전 DB 설치 (1회).

jamdict-data 패키지는 Windows에서 빌드 중 파일 잠금(WinError 32)으로 자주 실패한다.
이 스크립트는 빌드 단계를 건너뛰고 PyPI sdist에서 prebuilt DB(jamdict.db.xz)만 받아
SHA-256 해시 검증 → 임시 파일 압축 해제 → SQLite 무결성 검증 → os.replace() 원자적 교체로
~/.jamdict/data/jamdict.db 에 안전하게 설치한다.
"""

from __future__ import annotations

import hashlib
import io
import json
import lzma
import os
import shutil
import sqlite3
import tarfile
import tempfile
import urllib.request
from pathlib import Path

VERSION = "1.5"
DEST = Path.home() / ".jamdict" / "data" / "jamdict.db"
META_TIMEOUT_SEC = 30.0
DOWNLOAD_TIMEOUT_SEC = 120.0


def verify_jamdict_db(path: Path) -> bool:
    """SQLite PRAGMA quick_check 및 핵심 테이블 존재 여부로 사전 DB 무결성을 검증."""
    if not path.is_file() or path.stat().st_size == 0:
        return False
    conn: sqlite3.Connection | None = None
    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        row = conn.execute("PRAGMA quick_check(1)").fetchone()
        if not row or str(row[0]).lower() != "ok":
            return False
        if conn.execute("SELECT 1 FROM character LIMIT 1").fetchone() is None:
            return False
        word_row = conn.execute(
            """
            SELECT 1 FROM Entry
            JOIN Kana ON Kana.idseq = Entry.idseq
            JOIN Sense ON Sense.idseq = Entry.idseq
            JOIN SenseGloss ON SenseGloss.sid = Sense.id
            WHERE TRIM(Kana.text) <> '' AND TRIM(SenseGloss.text) <> ''
            LIMIT 1
            """
        ).fetchone()
        return word_row is not None
    except (sqlite3.Error, OSError):
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def _fetch_bytes(url: str, *, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "screen-translater/2.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def download_and_verify_sdist(
    url: str,
    expected_sha256: str | None = None,
    *,
    timeout: float = DOWNLOAD_TIMEOUT_SEC,
) -> bytes:
    """타임아웃과 SHA-256 무결성 검증을 적용해 배포 파일 다운로드."""
    blob = _fetch_bytes(url, timeout=timeout)
    if expected_sha256:
        actual = hashlib.sha256(blob).hexdigest().lower()
        if actual != expected_sha256.strip().lower():
            raise ValueError(
                f"jamdict-data SHA-256 불일치: expected={expected_sha256}, actual={actual}"
            )
    return blob


def install_jamdict_db(
    dest: Path = DEST,
    *,
    version: str = VERSION,
    meta_timeout: float = META_TIMEOUT_SEC,
    download_timeout: float = DOWNLOAD_TIMEOUT_SEC,
) -> Path:
    """사전 DB가 없거나 손상된 경우 PyPI에서 안전하게 내려받아 원자적으로 설치."""
    if dest.exists():
        if verify_jamdict_db(dest):
            print(f"이미 정상 설치됨: {dest} ({dest.stat().st_size:,} bytes)")
            return dest
        print(f"기존 사전 DB가 손상되었거나 불완전함 → 재설치 진행: {dest}")

    meta_bytes = _fetch_bytes(
        f"https://pypi.org/pypi/jamdict-data/{version}/json",
        timeout=meta_timeout,
    )
    meta = json.loads(meta_bytes.decode("utf-8"))
    sdist = next(u for u in meta["urls"] if u["packagetype"] == "sdist")
    url = sdist["url"]
    expected_sha256 = (sdist.get("digests") or {}).get("sha256")
    if not expected_sha256:
        raise ValueError("PyPI 메타데이터에 SHA-256 해시가 없습니다.")

    print(f"다운로드: {url}")
    blob = download_and_verify_sdist(url, expected_sha256, timeout=download_timeout)

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
            member = next(m for m in tar.getmembers() if m.name.endswith("jamdict.db.xz"))
            extracted = tar.extractfile(member)
            if extracted is None:
                raise RuntimeError("sdist 아카이브에서 jamdict.db.xz 를 읽을 수 없습니다.")
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(dest.parent),
                prefix=f".{dest.name}.",
                suffix=".tmp",
                delete=False,
            ) as out:
                tmp_path = Path(out.name)
                print(f"압축 해제(임시 파일) → {tmp_path}")
                with lzma.open(extracted) as src:
                    shutil.copyfileobj(src, out)
                out.flush()

        if not verify_jamdict_db(tmp_path):
            raise RuntimeError("압축 해제된 jamdict.db SQLite 무결성 검증에 실패했습니다.")

        os.replace(tmp_path, dest)
        tmp_path = None
        print(f"완료: {dest} ({dest.stat().st_size:,} bytes)")
        return dest
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def main() -> None:
    install_jamdict_db(DEST)


if __name__ == "__main__":
    main()
