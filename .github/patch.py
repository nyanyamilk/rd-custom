#!/usr/bin/env python3
"""Patch RustDesk 1.5.3 for a locked-down self-hosted deployment.

Runs inside CI after `actions/checkout` (submodules: recursive).
Values arrive from RD_HOST / RD_KEY (GitHub Actions secrets).

Changes:
  1. libs/hbb_common/src/config.rs  RENDEZVOUS_SERVERS        -> our host
  2. libs/hbb_common/src/config.rs  RS_PUB_KEY                -> our server public key
  3. libs/hbb_common/src/config.rs  get_rendezvous_servers()  -> only the compiled list,
     so a user editing RustDesk2.toml cannot point the client anywhere else
  4. src/common.rs  check_software_update()  -> no-op (no update checks, no prompts)
  5. src/common.rs  using_public_server()    -> false (hides the "set up your own server" hint)
  6. src/common.rs  get_builtin_option()     -> force hide-server-settings and
     hide-network-settings to "Y" (removes the ID/relay + whole network settings tab)

Every replacement must match exactly once; otherwise the script exits non-zero so
a moved upstream symbol fails the build instead of shipping an unpatched binary.
"""

import os
import re
import sys

HOST = os.environ.get("RD_HOST", "").strip()
KEY = os.environ.get("RD_KEY", "").strip()

if not HOST or not KEY:
    sys.exit("FAILED: RD_HOST and RD_KEY must both be set")

CONFIG = "libs/hbb_common/src/config.rs"
COMMON = "src/common.rs"


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def sub_once(text, pattern, repl, label, flags=0):
    new, count = re.subn(pattern, repl, text, flags=flags)
    if count != 1:
        sys.exit("FAILED: expected exactly 1 match for %s, found %d" % (label, count))
    return new


def replace_fn_body(text, signature, new_body, label):
    """Replace a function's whole body, brace-matched from its signature line."""
    start = text.find(signature)
    if start < 0:
        sys.exit("FAILED: %s not found" % label)
    nl = "\r\n" if "\r\n" in text[: start + 2000] else "\n"
    new_body = new_body.replace("\n", nl).replace(nl + nl, nl)
    brace = text.find("{", start)
    depth = 0
    i = brace
    while i < len(text):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    else:
        sys.exit("FAILED: unbalanced braces while patching %s" % label)
    return text[:start] + new_body + text[i + 1:]


# --- 1/2/3: server address, public key, and a config-proof server list -----
src = read(CONFIG)

src = sub_once(
    src,
    r"(pub const RENDEZVOUS_SERVERS: &\[&str\] = &\[)[^\]]*(\];)",
    lambda m: m.group(1) + '"%s"' % HOST + m.group(2),
    "RENDEZVOUS_SERVERS",
)
src = sub_once(
    src,
    r'(pub const RS_PUB_KEY: &str = ")[^"]*(";)',
    lambda m: m.group(1) + KEY + m.group(2),
    "RS_PUB_KEY",
)
src = replace_fn_body(
    src,
    "pub fn get_rendezvous_servers() -> Vec<String>",
    """pub fn get_rendezvous_servers() -> Vec<String> {
        // custom build: the compiled list is the only source of truth, so editing
        // custom-rendezvous-server / rendezvous-servers in the config has no effect
        RENDEZVOUS_SERVERS.iter().map(|x| x.to_string()).collect()
    }""",
    "get_rendezvous_servers()",
)
write(CONFIG, src)

# --- 4/5/6: update checks, public-server hint, hidden settings -------------
src = read(COMMON)

src = replace_fn_body(
    src,
    "pub fn check_software_update()",
    """pub fn check_software_update() {
    // custom build: update checking is compiled out
}""",
    "check_software_update()",
)

src = replace_fn_body(
    src,
    "pub fn using_public_server() -> bool",
    """pub fn using_public_server() -> bool {
    // custom build: our own server is compiled in, never the public one
    false
}""",
    "using_public_server()",
)

nl = "\r\n" if "\r\n" in src else "\n"
anchor = re.search(r"pub fn get_builtin_option\(key: &str\) -> String \{(\r?\n)", src)
if not anchor:
    sys.exit("FAILED: get_builtin_option() signature not found")
inject = (
    "    // custom build: these settings sections are not offered to users at all" + nl
    + '    if key == "hide-server-settings" || key == "hide-network-settings" {' + nl
    + '        return "Y".to_owned();' + nl
    + "    }" + nl
)
src = src[: anchor.end()] + inject + src[anchor.end():]
write(COMMON, src)

# --- verify -----------------------------------------------------------------
cfg = read(CONFIG)
common = read(COMMON)

for needle, label in (
    ('"%s"' % HOST, "host"),
    (KEY, "public key"),
):
    if needle not in cfg:
        sys.exit("FAILED: %s missing after patching" % label)
if "rs-ny.rustdesk.com" in cfg:
    sys.exit("FAILED: official rendezvous server still present")
if "custom-rendezvous-server\").is_empty()" in cfg:
    sys.exit("FAILED: get_rendezvous_servers still honours the config option")
if "do_check_software_update" in common[common.find("pub fn check_software_update()"):][:200]:
    sys.exit("FAILED: check_software_update() still schedules a check")
if "hide-network-settings" not in common:
    sys.exit("FAILED: builtin hide options not injected")

print("OK rendezvous :", re.search(r"RENDEZVOUS_SERVERS: &\[&str\] = &\[[^\]]*\]", cfg).group(0))
print("OK pubkey     :", re.search(r'RS_PUB_KEY: &str = "[^"]*"', cfg).group(0))
print("OK server list: config overrides removed")
print("OK update check disabled, public-server hint disabled, network settings hidden")
