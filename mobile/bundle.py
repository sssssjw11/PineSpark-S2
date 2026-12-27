"""Portable, allowlisted Android + MaixPy release. Run after building the APK."""
from hashlib import sha256
from pathlib import Path
import re
import tempfile
from xml.etree import ElementTree
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from build_cards import render

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "PineDive-Live/"
APK = "apps/divelive/PineDive-Live.apk"
PATTERNS = (
    "apps/divelive/*.py", "apps/divelive/app.yaml", "apps/divelive/icon.png", APK,
    "pinecore/*.py", "tools/deploy_board.py",
    "mobile/android/**/*.java", "mobile/android/**/*.xml", "mobile/*.py", "mobile/*.ps1",
    "mobile/android-test/settings.gradle", "mobile/android-test/build.gradle",
    "mobile/android-test/gradle.properties",
    "mobile/android-test/.gitignore", "mobile/android-test/*.py", "mobile/android-test/src/**/*.java",
    "mobile/checks/geometry.json", "mobile/vendor/qrcodegen-1.8.0.jar",
    "mobile/vendor/LICENSE-qrcodegen.txt", "mobile/tests/*.java", "mobile/tests/*.py",
    "mobile/checks/*.png", "mobile/test-receipt.jpg", "mobile/sample-*.png",
    "mobile/README.md", "mobile/DEMO.md", "mobile/VERIFY.md", "mobile/.gitignore",
    "mobile/cards-source.html", "mobile/demo.html", "output/pdf/PineDive-samples-A4.pdf",
)
EXCLUDE = {"mobile/checks/point.png"}  # Obsolete screen from the 0.1 prototype.


def collect():
    manifest = ElementTree.parse(ROOT / "mobile/android/AndroidManifest.xml").getroot()
    version = manifest.attrib["{http://schemas.android.com/apk/res/android}versionName"]
    config = (ROOT / "apps/divelive/app.yaml").read_text(encoding="utf-8")
    if (not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or "version: " + version not in config.splitlines()):
        raise ValueError("Check phone and board version")
    sources = {}
    for pattern in PATTERNS:
        found = list(ROOT.glob(pattern))
        if not found:
            raise FileNotFoundError(pattern)
        for path in found:
            name = path.relative_to(ROOT).as_posix()
            if name in EXCLUDE:
                continue
            if (path.is_symlink() or ROOT not in path.resolve().parents or not path.is_file()
                    or path.stat().st_size >= 2_000_000):
                raise ValueError("Unexpected input: " + name)
            sources[name] = path.read_bytes()
    for path in (ROOT / "LICENSE", ROOT.parent / "LICENSE"):
        if path.is_file() and not path.is_symlink():
            sources["LICENSE"] = path.read_bytes()
            break
    if "LICENSE" not in sources:
        raise FileNotFoundError("LICENSE")
    if sources["mobile/demo.html"] != render():
        raise ValueError("Refresh the single-file demonstration with mobile/build_cards.py")
    if not sources[APK].startswith(b"PK"):
        raise ValueError("Build the APK first")
    digest = sha256(sources[APK]).hexdigest()
    sources["README.md"] = (
        f"# 松手 · PineDive Live {version}\n\n"
        "让拿着手机的人自己点。松果可以找入口、帮人当面指路，也能把手边的实物转成手机草稿。\n\n"
        "1. 看[安装与配对](mobile/README.md)，或直接安装[安卓应用](apps/divelive/PineDive-Live.apk)。\n"
        "2. 在电脑浏览器打开[离线样张台](mobile/demo.html)，按 4 现场出题，按 F 放大。\n"
        "3. 参照[现场演示顺序](mobile/DEMO.md)。如果反光，可用[A4 打印版](output/pdf/PineDive-samples-A4.pdf)。\n"
        "4. 查看[验证与复现](mobile/VERIFY.md)。解压后在当前目录先运行 python mobile/verify_files.py。\n\n"
        f"APK SHA-256 为 {digest}。本地调试签名，不含发布私钥、配对票据及模型密钥。\n"
    ).encode("utf-8")
    for name, data in sources.items():
        if name.endswith((".jks", ".keystore", ".p12", ".pem", ".pyc", ".idsig")):
            raise ValueError(name)
        if name.endswith((".py", ".java", ".md", ".yaml", ".xml", ".ps1", ".gradle")):
            if re.search(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|PD1\|\d+\.\d+\.\d+\.\d+\|\d+\|[\w-]{43}\|[\w-]{32}|sk-[a-zA-Z0-9_-]{27,}", data):
                raise ValueError("Review sensitive input in " + name)
    sources["SHA256SUMS"] = "".join(
        sha256(data).hexdigest() + "  " + name + "\n" for name, data in sorted(sources.items())
    ).encode("utf-8")
    return version, sources


def main():
    version, sources = collect()
    out = ROOT / "artifacts" / ("PineDive-Live-" + version + ".zip")
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as staging:
        draft = Path(staging) / out.name
        with ZipFile(draft, "w") as z:
            for name, data in sorted(sources.items()):
                entry = ZipInfo(PREFIX + name, date_time=(2026, 12, 27, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                z.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=8)
        with ZipFile(draft) as z:
            if z.testzip() or any(z.read(PREFIX + n) != d for n, d in sources.items()):
                raise ValueError("Release verification failed")
        draft.replace(out)
    print(out.name, len(sources), "files", out.stat().st_size, "bytes")
    print("SHA-256", sha256(out.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
