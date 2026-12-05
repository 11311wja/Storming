"""Write shared display assets and relative URLs for results that open offline."""

from importlib.resources import files
from os.path import relpath
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote


def file_href(path: Path, page: Path) -> str:
    target = path.resolve()
    try:
        relative = Path(relpath(target, start=page.parent.resolve()))
    except ValueError:
        return target.as_uri()
    return quote(relative.as_posix())


def write_asset(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def web_asset(directory: Path, name: str) -> Path:
    target = directory / name
    content = files("storming").joinpath("web", name).read_bytes()
    if not target.is_file() or target.read_bytes() != content:
        write_asset(target, content)
    return target


def plotly_asset_name() -> str:
    from plotly.offline import get_plotlyjs_version

    return f"plotly-{get_plotlyjs_version()}.min.js"
