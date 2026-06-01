"""jamdict 사전 DB 설치 (1회).

jamdict-data 패키지는 Windows에서 빌드 중 파일 잠금(WinError 32)으로 자주 실패한다.
이 스크립트는 빌드 단계를 건너뛰고 PyPI sdist에서 prebuilt DB(jamdict.db.xz)만 받아
~/.jamdict/data/jamdict.db 로 직접 압축 해제한다. Jamdict()가 자동으로 이 경로를 찾음.
"""

import io
import json
import lzma
import shutil
import tarfile
import urllib.request
from pathlib import Path

VERSION = "1.5"
DEST = Path.home() / ".jamdict" / "data" / "jamdict.db"


def main() -> None:
    if DEST.exists() and DEST.stat().st_size > 100_000_000:
        print(f"이미 설치됨: {DEST} ({DEST.stat().st_size:,} bytes)")
        return

    meta = json.loads(
        urllib.request.urlopen(f"https://pypi.org/pypi/jamdict-data/{VERSION}/json").read()
    )
    url = next(u["url"] for u in meta["urls"] if u["packagetype"] == "sdist")
    print(f"다운로드: {url}")
    blob = urllib.request.urlopen(url).read()

    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        member = next(m for m in tar.getmembers() if m.name.endswith("jamdict.db.xz"))
        xz_bytes = tar.extractfile(member).read()

    DEST.parent.mkdir(parents=True, exist_ok=True)
    print(f"압축 해제 → {DEST}")
    with lzma.open(io.BytesIO(xz_bytes)) as src, open(DEST, "wb") as out:
        shutil.copyfileobj(src, out)
    print(f"완료: {DEST} ({DEST.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
