"""Keep Chrome's native bridge compatible with the router's signing team."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import tarfile
import shutil
import tempfile
import plistlib
import subprocess


# Builds up to 20770 use named functions and backtick strings; 26605 inlines
# the same helpers as anonymous functions with double-quoted strings.
Q = "[`\"]"
CALL = r"(?:[\w$]+\.[\w$]+|\(0,[\w$]+\.[\w$]+\))\(\)"
LIFECYCLE_MARKER = re.compile(
    rf"e\.codexHome,{Q}plugins{Q},{Q}cache{Q}\),[\w$]+=e\.pluginRoot;"
)


def patch_runtime(source: str) -> str:
    """Patch the upstream lifecycle, including refresh, registry and uninstall.

    Anchors describe the functions in builds 13536 through 38623; any drift
    blocks the build. 38623 drops the plugin resource registry, so its two
    patches apply only while that registry exists.
    """
    helper = "require(require(`node:path`).join(__dirname,`chrome-bridge.cjs`))"
    selector = re.compile(
        rf"(?P<head>async function(?: [\w$]+)?\(e\)\{{)let t={CALL},"
        rf"[\w$]+=\(0,[\w$]+\.join\)\({LIFECYCLE_MARKER.pattern}"
    )
    matches = list(selector.finditer(source))
    if len(matches) != 1:
        raise RuntimeError("could not find Chrome native-host path selector")
    end = matches[0].end("head")
    source = source[:end] + f"if(process.platform===`darwin`)return {helper}.selectHost(e);" + source[end:]
    # 38623 swaps the manifest-path and contents names and tolerates denied
    # optional browser directories inside the write loop.
    registration = re.compile(
        r"async function(?: [\w$]+)?\(e\)\{let t=\{allowed_origins:[\s\S]*?"
        r"(?P<tail>await Promise\.all\((?P<paths>[\w$]+)\.map\(async [\w$]+=>\{[\s\S]*?\}\)\),"
        r"await (?:[\w$]+|async function\(e\)\{[\s\S]*?\})"
        r"\(\{manifestPath:(?P=paths)\[0\],nativeHostName:e\.nativeHostName\}\))\}"
    )
    matches = list(registration.finditer(source))
    if len(matches) != 1:
        raise RuntimeError("could not find Chrome native-host manifest writer")
    match = matches[0]
    # The real writer is exercised by staged boot, without modifying global
    # Chrome registrations while another desktop instance is running.
    tail = match.group('tail')
    replacement = (
        "if(process.env.CODEX_MUX_LAUNCH_CHECK===`1`){"
        f"if(e.extensionHostPath!=={helper}.selectHost({{}}))throw Error(`Router Chrome host mismatch`);"
        "console.log(`codex-router-chrome-registration-ready`);return;}"
        + tail + f";{helper}.guard({match.group('paths')},e)"
    )
    source = source[:match.start('tail')] + replacement + source[match.end('tail'):]
    uninstall = re.compile(
        r"async function [\w$]+\(e\)\{let t=[\w$]+\(e\.pluginName\);"
        r"if\((?:t==null|null==t)\)return;(?=let [\w$]+=[\w$]+\.parse\(e\.marketplaceName\))"
    )
    if len(uninstall.findall(source)) != 1:
        raise RuntimeError("could not find Chrome native-host uninstall lifecycle")
    source = uninstall.sub(lambda m: m[0] + f"if(e.pluginName===`chrome`){helper}.stop(true);", source)
    # Upstream removes registry entries by plugin-cache path. Our bridge is
    # outside that cache: additionally match its exact path and owning home.
    removal = re.compile(
        r"(?P<head>(?:return [\w$]+!=null|null!=\([\w$]+=[\w$]+\([\w$]+\)\))&&"
        r"(?P<entry>[\w$]+)\.nativeHostNames\.includes\((?P<host>[\w$]+)\.nativeHostName\)&&)"
        r"(?P<tail>\(0,[\w$]+\.isAbsolute\)\((?P=entry)\.paths\.extensionHostPath\)&&"
        r"[\w$]+\((?P=entry)\.paths\.extensionHostPath,(?P=host)\.pluginCacheRoot\))"
    )
    if "nativeHostNames" not in source:
        return source
    if len(removal.findall(source)) != 1:
        raise RuntimeError("could not find Chrome native-host registry removal")
    source = removal.sub(
        lambda m: m["head"] + f"(({m['entry']}.paths.codexHome==={m['host']}.codexHome&&"
        f"{m['entry']}.paths.extensionHostPath==={helper}.selectHost({{}}))||({m['tail']}))",
        source,
    )
    registry = re.compile(
        r"(async function(?: [\w$]+)?\(e\)\{)(await Promise\.all\([\w$]+\(\{codexHome:e\.codexHome\}\)"
        r"\.map\(async t=>\{(?:var [\w$,]+;)?let\{contents:[\w$]+,resources:[\w$]+\}=)"
    )
    if len(registry.findall(source)) != 1:
        raise RuntimeError("could not find Chrome native-host registry writer")
    source = registry.sub(lambda m: m[1] + "if(process.env.CODEX_MUX_LAUNCH_CHECK===`1`)return;" + m[2], source)
    return source


def patch_runtime_bundle(build: Path, helper: Path) -> Path:
    """Patch the one desktop chunk holding the lifecycle and add its helper.

    Build 13536 bundles the lifecycle into bootstrap; 20052 moved it to a
    shared chunk, and 26605 to an early-bootstrap chunk.
    """
    chunks = [
        path for path in sorted(build.glob("*.js"))
        if LIFECYCLE_MARKER.search(path.read_text(encoding="utf-8"))
    ]
    if len(chunks) != 1:
        raise RuntimeError(f"expected one Chrome native-host lifecycle chunk, found {len(chunks)}")
    chunks[0].write_text(patch_runtime(chunks[0].read_text(encoding="utf-8")), encoding="utf-8")
    shutil.copy2(helper, build / helper.name)
    return chunks[0]

def validate_bridge(app: Path) -> bool:
    """Verify the packaged compatibility bridge before a staged boot can pass."""
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    team = info.get("CodexMuxSigningTeamIdentifier")
    archive = app / "Contents/Resources/plugin-signatures/openai-bundled/chrome/plugin.tar.gz"
    if team in (None, "adhoc") or not archive.is_file():
        return False
    bridge = app / BRIDGE_RELATIVE
    data = bridge.read_bytes()
    if not any(
        data[layout.shim:layout.shim + len(shim := team_comparison_shim(team, layout))] == shim
        and all(data[call:call + 4] == branch(call, layout.shim, link=True) for call in layout.team_comparisons)
        for layout in set(HOST_LAYOUTS.values())
    ):
        raise RuntimeError("packaged Chrome bridge does not match the router signing team")
    subprocess.run(["codesign", "--verify", "--strict", str(bridge)], check=True, capture_output=True)
    return True


@dataclass(frozen=True)
class BridgeLayout:
    """Where one bridge binary compares peer teams: the two first memcmp calls
    of the authorizer's (team, identifier) table walks, the memcmp stub, and
    zero padding at the end of __TEXT for the shim."""

    shim: int
    memcmp: int
    team_comparisons: tuple[int, int]


# Builds through 26.1106.51428 re-sign the same arm64 bridge: every byte before
# the signature at 0xFC690 matches 13536 (SHA-256 c945c8f297835293c7d9a67769ef
# b0ecf24af665e0020505157b30e6794e94e6). 26.1209.21633 rebuilt it; 26.1209.22210
# re-signs that binary unchanged before its signature at 0xDE1A0.
LAYOUT_26605 = BridgeLayout(0xAFD00, 0x85560, (0x2A104, 0x2A16C))
LAYOUT_38623 = BridgeLayout(0x96600, 0x712E4, (0x23E90, 0x23EF4))
# Refuse any other binary.
HOST_LAYOUTS = {
    "cc43d9b512e43965eb70e8cdcf304b48b4c413516e9fc176c3e3f8de22bf827c": LAYOUT_26605,  # 26.1007.71326
    "39a8f8d2885c416479b7eab3b7ca2e2a9c1b7d39945b456bb3da18977949aa21": LAYOUT_26605,  # 26.1013.31256
    "2296f0eb19652d45cebe67cf26e454eef52031a40b9ed2d21184c761f67f05cd": LAYOUT_26605,  # 26.1013.40934
    "938f0238ba1c05d87d6def4551f548bef457112edc72908a567dca76b0e90cc1": LAYOUT_26605,  # 26.1106.51428
    "7e00fd01cdcae63acc03434e27c4091a06074d37bba39fe5889eb0d7c797dedf": LAYOUT_38623,  # 26.1209.21633
    "e033241bf9ff8ce761af2b019a13b821a5be1e7ce32f338702e14d8f8cc0787a": LAYOUT_38623,  # 26.1209.22210
}
BRIDGE_RELATIVE = Path("Contents/Resources/router-chrome-bridge/ChatGPT for Chrome")
_SHIM = bytes.fromhex(
    "5f2800f1e1020054090040f90a1040794b8688d26b88a6f26b46c6f2eb88e9f2"
    "3f010beb8c49865240014c7aa1010054290040f92a1040796ba886d28bc6a6f2"
    "eba6c9f2cb2ae7f23f010bebcc888a5240014c7a6100005400008052c0035fd600000014"
)


def branch(source: int, target: int, *, link: bool = False) -> bytes:
    delta = target - source
    if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
        raise RuntimeError("Chrome bridge branch target is out of range")
    return struct.pack("<I", (0x94000000 if link else 0x14000000) | ((delta // 4) & 0x3FFFFFF))


def team_comparison_shim(team: str, layout: BridgeLayout) -> bytes:
    """Accept the exact router team when comparing an OpenAI team tuple.

    All other comparisons still call memcmp. Existing code-identifier and
    parent-process checks remain in the original native authorizer.
    """
    if re.fullmatch(r"[A-Z0-9]{10}", team) is None:
        raise RuntimeError("Chrome bridge requires a ten-character Apple signing team")
    code = bytearray(_SHIM)
    words = [int.from_bytes(team[i:i + 2].encode("ascii"), "little") for i in range(0, 10, 2)]
    for offset, opcode, word in zip(
        (56, 60, 64, 68, 76),
        (0xD280000B, 0xF2A0000B, 0xF2C0000B, 0xF2E0000B, 0x5280000C),
        words,
    ):
        struct.pack_into("<I", code, offset, opcode | word << 5)
    code[-4:] = branch(layout.shim + len(code) - 4, layout.memcmp)
    return bytes(code)


def patch_bridge(data: bytes, team: str) -> bytes:
    layout = HOST_LAYOUTS.get(hashlib.sha256(data).hexdigest())
    if layout is None:
        raise RuntimeError("unsupported Chrome native bridge; its signing checks need review")
    shim = team_comparison_shim(team, layout)
    if data[layout.shim:layout.shim + len(shim)] != bytes(len(shim)):
        raise RuntimeError("Chrome bridge padding changed")
    patched = bytearray(data)
    for call in layout.team_comparisons:
        if data[call:call + 4] != branch(call, layout.memcmp, link=True):
            raise RuntimeError("Chrome bridge team comparison changed")
        patched[call:call + 4] = branch(call, layout.shim, link=True)
    patched[layout.shim:layout.shim + len(shim)] = shim
    return bytes(patched)


def build_bridge(app: Path, team: str) -> Path | None:
    archive = app / "Contents/Resources/plugin-signatures/openai-bundled/chrome/plugin.tar.gz"
    if not archive.is_file():
        return None
    with tarfile.open(archive) as package:
        member = package.extractfile("extension-host/macos/arm64/ChatGPT for Chrome")
        if member is None:
            raise RuntimeError("bundled Chrome native bridge is missing")
        patched = patch_bridge(member.read(), team)
    target = app / BRIDGE_RELATIVE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(patched)
    target.chmod(0o755)
    return target


def register_bridge(app: Path, home: Path) -> None:
    bridge = app / BRIDGE_RELATIVE
    manifest = home / "Library/Application Support/Google/Chrome/NativeMessagingHosts/com.openai.codexextension.json"
    if not bridge.is_file() or not manifest.is_file():
        return
    data = json.loads(manifest.read_text())
    if data.get("name") != "com.openai.codexextension" or data.get("type") != "stdio":
        raise RuntimeError("unexpected Chrome native-host registration")
    data["path"] = str(bridge)
    # Preserve every existing extension origin and replace only after writing.
    with tempfile.NamedTemporaryFile(mode="w", dir=manifest.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            json.dump(data, temporary, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fchmod(temporary.fileno(), manifest.stat().st_mode & 0o777)
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary_path, manifest)
    finally:
        temporary_path.unlink(missing_ok=True)
