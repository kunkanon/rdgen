#!/usr/bin/env python3
"""Hide the Remote-ID connect box unless the user is logged into an account.

Tidrax Connect (outgoing / account-enabled builds): show a Login CTA instead of
the free-form ID field when there is no console session.

Tidrax Agent (disable-account): hide the ID field entirely (no login UI).

Soft UX only — does not gate hbbs. Server Pro LOGGED_IN_ONLY is still required
for hard enforcement.

Idempotent via marker comments. Fails loudly if expected patterns are missing.

Usage:
    python requireLoginForIdConnect.py [--rustdesk-root PATH]
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

MARKER = "RDGEN_REQUIRE_LOGIN_FOR_ID_CONNECT"


def read_file(path: pathlib.Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise SystemExit(f"requireLoginForIdConnect: file not found: {path}") from exc


def write_file(path: pathlib.Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def ensure_import(text: str, import_line: str) -> str:
    if import_line in text:
        return text
    match = re.search(r"(^(?:import |export ).+\n)+", text, flags=re.M)
    if not match:
        raise SystemExit(
            "requireLoginForIdConnect: could not find import block to insert "
            f"{import_line!r}"
        )
    insert_at = match.end()
    return text[:insert_at] + import_line + "\n" + text[insert_at:]


def replace_once(text: str, pattern: str, replacement: str, label: str) -> str:
    new_text, count = re.subn(pattern, replacement, text, count=1, flags=re.S)
    if count != 1:
        raise SystemExit(
            f"requireLoginForIdConnect: expected pattern not found ({label}); "
            "refusing to build without login-gated ID connect"
        )
    return new_text


DESKTOP_HELPER = f"""
  // {MARKER}: helper
  Widget _buildIdConnectGate(BuildContext context) {{
    if (bind.isDisableAccount()) {{
      return const SizedBox.shrink();
    }}
    if (gFFI.userModel.isLogin) {{
      return Row(
        children: [
          Flexible(child: _buildRemoteIDTextField(context)),
        ],
      );
    }}
    return Container(
      constraints: const BoxConstraints(maxWidth: 600),
      child: Container(
        width: 320 + 20 * 2,
        padding: const EdgeInsets.fromLTRB(20, 24, 20, 22),
        decoration: BoxDecoration(
          borderRadius: const BorderRadius.all(Radius.circular(13)),
          border: Border.all(color: Theme.of(context).colorScheme.background),
        ),
        child: Column(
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
    );
  }}

"""

MOBILE_HELPER = f"""
  // {MARKER}: helper
  Widget _buildIdConnectGate() {{
    if (bind.isDisableAccount()) {{
      return const SizedBox.shrink();
    }}
    if (gFFI.userModel.isLogin) {{
      return _buildRemoteIDTextField();
    }}
    return Align(
      alignment: Alignment.topCenter,
      child: Container(
        constraints: kMobilePageConstraints,
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 2),
          child: Ink(
            decoration: BoxDecoration(
              color: Theme.of(context).cardColor,
              borderRadius: const BorderRadius.all(Radius.circular(13)),
            ),
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    translate('Login'),
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  const SizedBox(height: 8),
                  Text(translate('Use the account you registered to login')),
                  const SizedBox(height: 12),
                  Align(
                    alignment: Alignment.centerRight,
                    child: ElevatedButton(
                      onPressed: () async {{
                        await loginDialog();
                      }},
                      child: Text(translate('Login')),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }}

"""


def patch_desktop(root: pathlib.Path) -> bool:
    path = root / "flutter" / "lib" / "desktop" / "pages" / "connection_page.dart"
    text = read_file(path)
    if MARKER in text:
        print(f"requireLoginForIdConnect: already applied: {path}")
        return False

    text = ensure_import(text, "import '../../common/widgets/login.dart';")

    text = replace_once(
        text,
        r"Row\(\s*children: \[\s*Flexible\(child: _buildRemoteIDTextField\(context\)\),\s*\],\s*\)\.marginOnly\(top: 22\),",
        f"Obx(() => _buildIdConnectGate(context)).marginOnly(top: 22), // {MARKER}: gate",
        "desktop ID Row",
    )

    text = replace_once(
        text,
        r"(\n  /// Callback for the connect button\.\n  /// Connects to the selected peer\.\n  void onConnect\()",
        "\n" + DESKTOP_HELPER + r"\1",
        "desktop helper insert",
    )

    text = replace_once(
        text,
        r"void onConnect\(\s*\{bool isFileTransfer = false,\s*bool isViewCamera = false,\s*bool isTerminal = false,\s*bool isTcpTunneling = false\}\) \{\s*var id = _idController\.id;",
        "void onConnect(\n"
        "      {bool isFileTransfer = false,\n"
        "      bool isViewCamera = false,\n"
        "      bool isTerminal = false,\n"
        "      bool isTcpTunneling = false}) {\n"
        f"    // {MARKER}: guard\n"
        "    if (!bind.isDisableAccount() && !gFFI.userModel.isLogin) {\n"
        "      loginDialog();\n"
        "      return;\n"
        "    }\n"
        "    var id = _idController.id;",
        "desktop onConnect guard",
    )

    write_file(path, text)
    print(f"requireLoginForIdConnect: patched {path}")
    return True


def patch_mobile(root: pathlib.Path) -> bool:
    path = root / "flutter" / "lib" / "mobile" / "pages" / "connection_page.dart"
    text = read_file(path)
    if MARKER in text:
        print(f"requireLoginForIdConnect: already applied: {path}")
        return False

    text = ensure_import(text, "import '../../common/widgets/login.dart';")

    text = replace_once(
        text,
        r"(\s+)_buildRemoteIDTextField\(\),",
        rf"\1Obx(() => _buildIdConnectGate()), // {MARKER}: gate",
        "mobile ID field",
    )

    text = replace_once(
        text,
        r"(\n  /// Callback for the connect button\.\n  /// Connects to the selected peer\.\n  void onConnect\(\) \{)",
        "\n" + MOBILE_HELPER + r"\1",
        "mobile helper insert",
    )

    text = replace_once(
        text,
        r"void onConnect\(\) \{\s*var id = _idController\.id;\s*connect\(context, id\);",
        "void onConnect() {\n"
        f"    // {MARKER}: guard\n"
        "    if (!bind.isDisableAccount() && !gFFI.userModel.isLogin) {\n"
        "      loginDialog();\n"
        "      return;\n"
        "    }\n"
        "    var id = _idController.id;\n"
        "    connect(context, id);",
        "mobile onConnect guard",
    )

    write_file(path, text)
    print(f"requireLoginForIdConnect: patched {path}")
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
    changed |= patch_desktop(root)
    changed |= patch_mobile(root)
    if not changed:
        print("requireLoginForIdConnect: nothing to do")
    return 0


if __name__ == "__main__":
    sys.exit(main())
