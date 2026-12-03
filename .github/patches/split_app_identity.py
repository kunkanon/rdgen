"""Separate the visible RustDesk name from its privileged install identity."""

from pathlib import Path
import re
import sys


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text(encoding="utf-8")
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one patch point in {path}, found {count}: {old!r}")
    file.write_text(text.replace(old, new, 1), encoding="utf-8")


def main() -> None:
    config = Path("libs/hbb_common/src/config.rs")
    text = config.read_text(encoding="utf-8")
    match = re.search(
        r'(?m)^(\s*)pub static ref APP_NAME: RwLock<String> = RwLock::new\("RustDesk"\.to_owned\(\)\);$',
        text,
    )
    if not match:
        raise RuntimeError("Could not find APP_NAME in libs/hbb_common/src/config.rs")
    indent = match.group(1)
    install_static = (
        f'{indent}pub static ref INSTALL_NAME: RwLock<String> = '
        f'RwLock::new(String::new());'
    )
    config.write_text(
        text[: match.end()] + "\n" + install_static + text[match.end() :],
        encoding="utf-8",
    )

    replace_once(
        "src/common.rs",
        '    if let Some(app_name) = data.remove("app-name") {',
        '    if let Some(install_name) = data.remove("install-name") {\n'
        '        if let Some(install_name) = install_name.as_str() {\n'
        '            *config::INSTALL_NAME.write().unwrap() = install_name.to_owned();\n'
        '        }\n'
        '    }\n'
        '    if let Some(app_name) = data.remove("app-name") {',
    )
    replace_once(
        "src/common.rs",
        'pub fn get_app_name() -> String {\n'
        '    hbb_common::config::APP_NAME.read().unwrap().clone()\n'
        '}\n',
        'pub fn get_app_name() -> String {\n'
        '    hbb_common::config::APP_NAME.read().unwrap().clone()\n'
        '}\n'
        '\n'
        '/// Internal name used for OS services, install paths, and executable identity.\n'
        'pub fn get_install_app_name() -> String {\n'
        '    let install_name = hbb_common::config::INSTALL_NAME.read().unwrap().clone();\n'
        '    if install_name.is_empty() { get_app_name() } else { install_name }\n'
        '}\n',
    )
    replace_once(
        "src/common.rs",
        'pub fn get_uri_prefix() -> String {\n'
        '    format!("{}://", get_app_name().to_lowercase())\n'
        '}\n',
        'pub fn get_uri_prefix() -> String {\n'
        '    format!("{}://", get_install_app_name().to_lowercase())\n'
        '}\n',
    )
    for path in (
        "src/platform/windows.rs",
        "src/platform/macos.rs",
        "src/platform/linux.rs",
    ):
        file = Path(path)
        if not file.exists():
            if path.endswith("linux.rs"):
                continue
            raise RuntimeError(f"Required platform source is missing: {path}")
        text = file.read_text(encoding="utf-8")
        if "crate::get_install_app_name()" in text:
            raise RuntimeError(f"Patch already partially applied in {path}")
        text = text.replace("crate::get_app_name()", "crate::get_install_app_name()")
        file.write_text(text, encoding="utf-8")

    # Newer RustDesk versions split the Windows/macOS platform code into
    # submodules (e.g. src/platform/windows/installer_handoff.rs calls
    # validate_install_app_name(&crate::get_app_name())). Those must use the
    # install identity too, otherwise a display name such as "Tidrax Agent"
    # (with a space) fails with "Application name must start with a letter...".
    for sub_dir in ("src/platform/windows", "src/platform/macos", "src/platform/linux"):
        for sub_file in sorted(Path(sub_dir).glob("*.rs")) if Path(sub_dir).is_dir() else []:
            if sub_file.name.startswith("."):
                continue
            sub_text = sub_file.read_text(encoding="utf-8")
            if "crate::get_app_name()" not in sub_text:
                continue
            sub_file.write_text(
                sub_text.replace("crate::get_app_name()", "crate::get_install_app_name()"),
                encoding="utf-8",
            )
            print(f"split_app_identity: patched {sub_file}")

    windows = Path("src/platform/windows.rs")
    windows_text = windows.read_text(encoding="utf-8")
    for start, end in (
        ("fn get_import_config(", "\nfn get_create_service("),
        ("fn get_create_service(", "\nfn run_after_run_cmds("),
    ):
        begin = windows_text.index(start)
        finish = windows_text.index(end, begin)
        block = windows_text[begin:finish]
        # The service DisplayName appears with plain quotes in older sources and
        # with escaped quotes (\\") inside the format! string in newer ones.
        display_variants = (
            'DisplayName= \\"{app_name} Service\\"',
            'DisplayName= "{app_name} Service"',
        )
        display_pos = -1
        for variant in display_variants:
            display_pos = block.find(variant)
            if display_pos != -1:
                block = block.replace(variant, variant.replace("{app_name}", "{display_name}"), 1)
                break
        if display_pos == -1:
            raise RuntimeError(f"Could not find Windows service display name in {start}")
        # Add the display_name named argument only to the format! that uses it
        # (the next app_name argument after the DisplayName), whatever the
        # surrounding formatting. Other format! calls must not get an unused arg.
        arg = "app_name = crate::get_install_app_name()"
        arg_pos = block.find(arg, display_pos)
        if arg_pos == -1:
            raise RuntimeError(f"Could not find Windows service identity argument in {start}")
        arg_end = arg_pos + len(arg)
        block = (
            block[:arg_end]
            + ", display_name = crate::get_app_name()"
            + block[arg_end:]
        )
        windows_text = windows_text[:begin] + block + windows_text[finish:]
    windows.write_text(windows_text, encoding="utf-8")

    replace_once(
        "src/common.rs",
        'pub fn get_full_name() -> String {\n'
        '    format!(\n'
        '        "{}.{}",\n'
        '        hbb_common::config::ORG.read().unwrap(),\n'
        '        hbb_common::config::APP_NAME.read().unwrap(),\n'
        '    )\n'
        '}\n',
        'pub fn get_full_name() -> String {\n'
        '    format!(\n'
        '        "{}.{}",\n'
        '        hbb_common::config::ORG.read().unwrap(),\n'
        '        get_install_app_name(),\n'
        '    )\n'
        '}\n',
    )

    replace_once(
        "res/msi/preprocess.py",
        '    parser.add_argument(\n'
        '        "--app-name", type=str, default="RustDesk", help="The app name."\n'
        '    )\n',
        '    parser.add_argument(\n'
        '        "--app-name", type=str, default="RustDesk", help="The internal app name."\n'
        '    )\n'
        '    parser.add_argument(\n'
        '        "--display-name", type=str, default="", help="The user-facing app name."\n'
        '    )\n',
    )
    replace_once(
        "res/msi/preprocess.py",
        '            f\'{indent}<?define Product="{args.app_name}" ?>\\n\',\n'
        '            f\'{indent}<?define Description="{args.app_name} Installer" ?>\\n\',',
        '            f\'{indent}<?define Product="{args.app_name}" ?>\\n\',\n'
        '            f\'{indent}<?define DisplayName="{args.display_name}" ?>\\n\',\n'
        '            f\'{indent}<?define Description="{args.display_name} Installer" ?>\\n\',',
    )
    replace_once(
        "res/msi/preprocess.py",
        '    app_name = args.app_name\n'
        '    dist_dir = Path(sys.argv[0]).parent.joinpath(args.dist_dir).resolve()',
        '    app_name = args.app_name\n'
        '    args.display_name = args.display_name or app_name\n'
        '    dist_dir = Path(sys.argv[0]).parent.joinpath(args.dist_dir).resolve()',
    )
    replace_once(
        "res/msi/preprocess.py",
        '    update_license_file(app_name)',
        '    update_license_file(args.display_name)',
    )
    replace_once(
        "res/msi/preprocess.py",
        '    replace_app_name_in_langs(args.app_name)',
        '    replace_app_name_in_langs(args.display_name)',
    )
    replace_once(
        "res/msi/Package/Package.wxs",
        '<Package Name="$(var.Product)" Version=',
        '<Package Name="$(var.DisplayName)" Version=',
    )
    print("Visible app name and OS install identity are now separate.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"split_app_identity: {exc}", file=sys.stderr)
        raise
