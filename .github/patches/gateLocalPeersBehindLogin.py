#!/usr/bin/env python3
"""Gate Recent/Favorites behind login and hide the web-console icon.

Tidrax Connect (account-enabled builds): when there is no console session,
Recent (Temporary) and Favorites show the same Login CTA card used for the
Remote-ID gate instead of local peer lists.

Tidrax Agent (disable-account): leave Recent/Favorites unchanged (no login CTA).

Also force-hide the Address Book "More on web console" toolbar icon.

Soft UX only — does not gate hbbs.

Idempotent via marker comments. Fails loudly if expected patterns are missing.

Usage:
    python gateLocalPeersBehindLogin.py [--rustdesk-root PATH]
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

MARKER = "RDGEN_GATE_LOCAL_PEERS_BEHIND_LOGIN"


def read_file(path: pathlib.Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise SystemExit(f"gateLocalPeersBehindLogin: file not found: {path}") from exc


def write_file(path: pathlib.Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def ensure_import(text: str, import_line: str) -> str:
    if import_line in text:
        return text
    match = re.search(r"(^(?:import |export ).+\n)+", text, flags=re.M)
    if not match:
        raise SystemExit(
            "gateLocalPeersBehindLogin: could not find import block to insert "
            f"{import_line!r}"
        )
    insert_at = match.end()
    return text[:insert_at] + import_line + "\n" + text[insert_at:]


def replace_once(text: str, pattern: str, replacement: str, label: str) -> str:
    new_text, count = re.subn(pattern, replacement, text, count=1, flags=re.S)
    if count != 1:
        raise SystemExit(
            f"gateLocalPeersBehindLogin: expected pattern not found ({label}); "
            "refusing to build without login-gated local peers"
        )
    return new_text


LOGIN_CARD = f"""Center(
          child: Container(
            width: 320 + 20 * 2,
            padding: const EdgeInsets.fromLTRB(20, 24, 20, 22),
            decoration: BoxDecoration(
              borderRadius: const BorderRadius.all(Radius.circular(13)),
              border: Border.all(color: Theme.of(context).colorScheme.background),
            ),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  translate('Login'),
                  style: Theme.of(context).textTheme.titleMedium,
                ),
                const SizedBox(height: 8),
                Text(translate('Use the account you registered to login')),
                const SizedBox(height: 13),
                Align(
                  alignment: Alignment.centerRight,
                  child: SizedBox(
                    height: 28.0,
                    child: ElevatedButton(
                      onPressed: () async {{
                        await loginDialog();
                      }},
                      child: Text(translate('Login')),
                    ),
                  ),
                ),
              ],
            ),
          ),
        )"""


def gated_build(load_call: str) -> str:
    return (
        "  @override\n"
        "  Widget build(BuildContext context) {\n"
        f"    // {MARKER}: gate\n"
        "    return Obx(() {\n"
        "      if (!bind.isDisableAccount() && !gFFI.userModel.isLogin) {\n"
        f"        return {LOGIN_CARD};\n"
        "      }\n"
        "      final widget = super.build(context);\n"
        f"      {load_call}\n"
        "      return widget;\n"
        "    });\n"
        "  }"
    )


def patch_peers_view(root: pathlib.Path) -> bool:
    path = root / "flutter" / "lib" / "common" / "widgets" / "peers_view.dart"
    text = read_file(path)
    if MARKER in text:
        print(f"gateLocalPeersBehindLogin: already applied: {path}")
        return False

    text = ensure_import(text, "import 'login.dart';")

    text = replace_once(
        text,
        r"  @override\n"
        r"  Widget build\(BuildContext context\) \{\n"
        r"    final widget = super\.build\(context\);\n"
        r"    bind\.mainLoadRecentPeers\(\);\n"
        r"    return widget;\n"
        r"  \}",
        gated_build("bind.mainLoadRecentPeers();"),
        "RecentPeersView.build",
    )

    text = replace_once(
        text,
        r"  @override\n"
        r"  Widget build\(BuildContext context\) \{\n"
        r"    final widget = super\.build\(context\);\n"
        r"    bind\.mainLoadFavPeers\(\);\n"
        r"    return widget;\n"
        r"  \}",
        gated_build("bind.mainLoadFavPeers();"),
        "FavoritePeersView.build",
    )

    write_file(path, text)
    print(f"gateLocalPeersBehindLogin: patched {path}")
    return True


def patch_peer_tab_page(root: pathlib.Path) -> bool:
    path = root / "flutter" / "lib" / "common" / "widgets" / "peer_tab_page.dart"
    text = read_file(path)
    if MARKER in text:
        print(f"gateLocalPeersBehindLogin: already applied: {path}")
        return False

    text = replace_once(
        text,
        r"  bool _showWebConsole\(PeerTabModel model\) =>\n"
        r"      model\.currentTab == PeerTabIndex\.ab\.index &&\n"
        r"      gFFI\.userModel\.isLogin &&\n"
        r"      !gFFI\.abModel\.legacyMode\.value &&\n"
        r"      gFFI\.abModel\.current\.canWrite\(\);",
        "  bool _showWebConsole(PeerTabModel model) =>\n"
        f"      false; // {MARKER}: hide web console",
        "_showWebConsole",
    )

    write_file(path, text)
    print(f"gateLocalPeersBehindLogin: patched {path}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--rustdesk-root",
        type=pathlib.Path,
        default=pathlib.Path("."),
        help="Path to the checked-out rustdesk source tree",
    )
    args = parser.parse_args()
    root = args.rustdesk_root.resolve()

    changed = False
    changed |= patch_peers_view(root)
    changed |= patch_peer_tab_page(root)
    if not changed:
        print("gateLocalPeersBehindLogin: nothing to do")
    return 0


if __name__ == "__main__":
    sys.exit(main())
