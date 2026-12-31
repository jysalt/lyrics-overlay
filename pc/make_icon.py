"""모바일 앱 아이콘 PNG에서 PC용 bandi.ico를 생성한다.

바이너리 .ico를 저장소에 넣지 않기 위해 exe 빌드 시(CI) 실행한다.
실행: python pc/make_icon.py  (Pillow 필요)
"""

from pathlib import Path

from PIL import Image

PC_DIR = Path(__file__).resolve().parent
REPO_DIR = PC_DIR.parent
DEFAULT_SOURCE = (REPO_DIR / "app" / "src" / "main" / "res"
                  / "mipmap-xxxhdpi" / "ic_launcher.png")
DEFAULT_OUTPUT = PC_DIR / "bandi.ico"
ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48),
              (64, 64), (128, 128), (256, 256)]


def make_icon(source: Path = DEFAULT_SOURCE,
              output: Path = DEFAULT_OUTPUT) -> Path:
    with Image.open(source) as image:
        icon = image.convert("RGBA")
        # 원본(192px)보다 큰 256px 프레임까지 넣기 위해 먼저 키운다.
        if icon.size != (256, 256):
            icon = icon.resize((256, 256), Image.LANCZOS)
        icon.save(output, format="ICO", sizes=ICON_SIZES)
    return output


if __name__ == "__main__":
    print(make_icon())
