"""Read the local routing selection and prepare edits without writing to disk."""

import json
import re
import stat

from configure import SetupError, parse_domains, read_templates, render


PAC_LIST = re.compile(r"^[ \t]*var[ \t]+PROXY_DOMAINS[ \t]*=[ \t]*(\[[^\]]*\])[ \t]*;", re.M)
MATCH = re.compile(r"^[ \t]*match[ \t]*=[ \t]*\{[ \t]*domains[ \t]*=[ \t]*(\[[^\]]*\])[ \t]*\}[ \t]*(?:#[^\n]*)?$", re.M)
HEADER = re.compile(r"^[ \t]*(\[\[?[^\n\]]+\]\]?)[ \t]*(?:#[^\n]*)?$", re.M)
DISABLED = "# SpoofDPI domain editor: inactive rule\n"
END = "# SpoofDPI domain editor: end inactive rule\n"


def read_local(path, optional=False):
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise SetupError("Expected a local regular file for " + path.name + ".")
        return path.read_bytes()
    except FileNotFoundError:
        if optional:
            return None
        raise SetupError("No installed configuration found for " + path.name + ".") from None
    except OSError:
        raise SetupError("Could not read " + path.name + ".") from None


def array_values(literal):
    values = json.loads(re.sub(r",\s*\]$", "]", literal))
    if not isinstance(values, list) or not all(
            isinstance(v, str) and v and not re.search(r"[,\s]", v) for v in values):
        raise ValueError
    result = []
    for value in values:
        normalized = parse_domains(value)
        if len(normalized) != 1:
            raise ValueError
        result.append(("*." if value.startswith("*.") else "") + normalized[0])
    return result


def patterns(domains):
    return [item for name in domains for item in (name, "*." + name)]


def between(text, match, replacement):
    return text[:match.start(1)] + replacement + text[match.end(1):]


def rule_span(text, domains):
    """Locate one complete rule that covers precisely this PAC list."""
    headers = list(HEADER.finditer(text))
    wanted = set(patterns(domains))
    candidates = []
    for i, header in enumerate(headers):
        title = header[1].replace(" ", "").replace("\t", "")
        if title != "[[rules]]":
            continue
        start = header.start()
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        block = text[start:end]
        matches = list(MATCH.finditer(block))
        if len(matches) != 1:
            continue
        try:
            found = set(array_values(matches[0][1]))
        except ValueError:
            continue
        if found == wanted:
            # A subsequent nested table is part of this rule, not an independent rule.
            if i + 1 < len(headers) and re.match(r"\[+\s*rules\s*\.", headers[i + 1][1]):
                raise SetupError("The selected TOML rule uses unsupported nested tables.")
            candidates.append((start, end, block, matches[0]))
    if len(candidates) != 1:
        raise SetupError("Could not identify one matching rule in spoofdpi.toml. Check the local configuration.")
    return candidates[0]


def toml_renderer(templates, original, domains, managed_empty):
    if original == render(templates, domains)["spoofdpi.toml"]:
        # Use the installer's canonical empty and nonempty forms for managed files.
        return lambda new: render(templates, new)["spoofdpi.toml"]

    headers = {h[1] for h in HEADER.finditer(original)}
    if (managed_empty and "[app]" in headers and headers <= {"[app]", "[dns]", "[https]"}
            and DISABLED not in original and END not in original
            and not re.search(r"(?m)^[ \t]*[\"']?rules[\"']?[ \t]*=", original)):
        # A user can customize the resolver while a setup-managed list is empty.
        # Its generated TOML has no rule to edit. Reinsert the standard rule,
        # keeping every byte of the current non-domain settings.
        def append_rule(new):
            if not new:
                return original
            rule = render(templates, new)["spoofdpi.toml"].split("[[rules]]", 1)[1]
            return original + ("" if original.endswith("\n") else "\n") + "\n[[rules]]" + rule
        return append_rule

    if not domains and original.count(DISABLED) == original.count(END) == 1:
        start = original.index(DISABLED)
        end = original.index(END, start) + len(END)
        lines = original[start + len(DISABLED):end - len(END)].splitlines(True)
        if not lines or any(not line.startswith("# ") for line in lines):
            raise SetupError("The saved inactive rule in spoofdpi.toml has changed.")
        block = "".join(line[2:] for line in lines)
        first, last, _, match = rule_span(block, [])
        if first != 0 or last != len(block):
            raise SetupError("Could not identify the inactive rule in spoofdpi.toml.")
    else:
        if DISABLED in original or END in original:
            raise SetupError("Check the inactive rule markers in spoofdpi.toml.")
        if not domains:
            raise SetupError("Could not identify the previous domain rule for the empty selection.")
        start, end, block, match = rule_span(original, domains)

    def updated(new):
        rule = between(block, match, json.dumps(patterns(new)))
        if not new:
            # Disable only this rule. Save its other options for the next addition.
            lines = rule.rstrip("\n").splitlines(True)
            rule = DISABLED + "".join("# " + line for line in lines) + "\n" + END
        return original[:start] + rule + original[end:]

    return updated


class Selection:
    def __init__(self, domains, originals, pac, pac_match, render_toml):
        self.domains = domains
        self.originals = originals
        self.pac = pac
        self.pac_match = pac_match
        self.render_toml = render_toml

    def updated(self, domains):
        files = {
            "spoofdpi.toml": self.render_toml(domains).encode("utf-8"),
            "proxy.pac": between(self.pac, self.pac_match, json.dumps(domains)).encode("utf-8"),
        }
        if "domains.txt" in self.originals:
            files["domains.txt"] = "".join(d + "\n" for d in domains).encode("utf-8")
        return files


def load_selection(bundle, config):
    if config.is_symlink() or (config / ".setup-components").is_symlink():
        raise SetupError("Inspect the symlinked configuration before editing.")
    if (config / ".uninstall-files-removed").exists() or (config / ".domains-retained").exists():
        raise SetupError("No active installation is available to edit.")
    try:
        receipt = read_local(config / ".setup-components" / "receipt.json", optional=True)
        if receipt is not None and json.loads(receipt)["phase"] != "installed":
            raise SetupError("Finish the interrupted uninstall before editing.")
        originals = {name: read_local(config / name) for name in ("proxy.pac", "spoofdpi.toml")}
        pac = originals["proxy.pac"].decode("utf-8")
        matches = list(PAC_LIST.finditer(pac))
        if len(matches) != 1 or "FindProxyForURL" not in pac:
            raise SetupError("Could not identify the local selection in proxy.pac.")
        domains = list(dict.fromkeys(array_values(matches[0][1])))
        if any(d.startswith("*.") for d in domains):
            raise SetupError("Expected base domains in proxy.pac.")
        saved = read_local(config / "domains.txt", optional=True)
        if saved is not None:
            if set(parse_domains(saved.decode("utf-8"))) != set(domains):
                raise SetupError("The saved list and proxy.pac differ. Reconcile them before editing.")
            originals["domains.txt"] = saved
        templates = read_templates(bundle)
        managed_empty = not domains and saved is not None and pac == render(templates, [])["proxy.pac"]
        writer = toml_renderer(templates, originals["spoofdpi.toml"].decode("utf-8"), domains, managed_empty)
        return Selection(domains, originals, pac, matches[0], writer)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise SetupError("Could not read the local domain configuration. Check its format.") from None
