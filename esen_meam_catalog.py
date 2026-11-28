"""MEAM source listings and paired file downloads."""

from ast import literal_eval
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import dataclass
from functools import lru_cache
from html import unescape
from io import BytesIO, StringIO
import json
import lzma
from pathlib import Path
import re
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode
from urllib.request import urlopen
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from esen_md import ELEMENT, MEAM_SYMBOL, validate_meam_pair


# NIST Interatomic Potentials Repository's regularly archived LAMMPS records.
NIST_ARCHIVE = "https://raw.githubusercontent.com/lmhale99/potentials-library/master/potential_LAMMPS"
NIST_CATALOG = NIST_ARCHIVE + ".csv"
NIST_ENTRIES = "https://www.ctcms.nist.gov/potentials/entry/"
LAMMPS_FILES = "https://github.com/lammps/lammps/blob/develop/potentials/"
LAMMPS_DOWNLOADS = "https://raw.githubusercontent.com/lammps/lammps/develop/potentials/"
POSTECH = "https://cmse.postech.ac.kr"
OPENKIM = "https://openkim.org"
OPENKIM_QUERY = "https://query.openkim.org/api"
OPENKIM_MEAM_DRIVER = "249792265679"
RECORD_ID = re.compile(r"[A-Za-z0-9_-]+")
FILENAME = re.compile(r"[A-Za-z0-9_+][A-Za-z0-9_.+-]*")
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"{kind}{number}" for kind in ("COM", "LPT") for number in range(10))}
MAX_SOURCE_BYTES = 4 * 1024 * 1024
POSTECH_ATTACHMENT = re.compile(
    r'<a\s+[^>]*href="(/index\.php\?module=file&amp;act=procFileDownload&amp;'
    r'file_srl=\d+&amp;sid=[0-9a-f]+)"[^>]*>\s*([^<]+?)\s*</a>'
)


@dataclass(frozen=True)
class MeamSource:
    name: str
    elements: frozenset[str]
    url: str
    record_id: str
    library: str = ""
    order: tuple[str, ...] = ()
    aliases: tuple[tuple[str, str], ...] = ()
    provider: str = ""
    archive: str = ""


@dataclass(frozen=True)
class DownloadedMeam:
    library: Path
    parameters: Path
    order: tuple[str, ...]
    aliases: dict[str, str]


# Parameter files shipped with LAMMPS for pair_style meam. Generic element
# libraries and the separate spline pair styles are not alloy records.
LAMMPS_MEAM = tuple(
    MeamSource(filename, frozenset(elements.split()), LAMMPS_FILES + filename, filename.removesuffix(".meam"),
               library, tuple(order.split()), tuple((element, symbol) for element, symbol
                                                    in zip(elements.split(), order.split()) if element != symbol))
    for filename, library, elements, order in (
        ("AlSiMgCuFe.meam", "library.meam", "Al Si Mg Cu Fe", "AlS SiS MgS CuS FeS"),
        ("Bi.meam", "library.meam", "Bi", "Bi"),
        ("Cu.meam", "library.meam", "Cu", "Cu"),
        ("MoCoNiVFeAlCr_2nn.meam", "library_2nn.meam", "Mo Co Ni V Fe Al Cr", "Mo Co Ni V Fe Al Cr"),
        ("Ni.meam", "library.meam", "Ni", "Ni"),
        ("SiC.meam", "library.meam", "Si C", "Si C"),
        ("WL.meam", "library.meam", "W", "WL"),
    )
)

# Board records with verified index order from the element-specific parameters.
POSTECH_MEAM = tuple(
    MeamSource(filename, frozenset(order.split()), f"{POSTECH}/lammps/{post}",
               f"postech-{post}-{filename.removesuffix('.meam')}", "library.meam",
               tuple(order.split()), provider="postech", archive=archive)
    for post, filename, order, archive in (
        (143066, "MgMn.meam", "Mg Mn", ""),
        (144395, "FeTiN.meam", "Fe Ti N", ""),
        (145509, "NbFeN.meam", "Nb Fe N", "NbFeN_lammps_meam.zip"),
        (139367, "CoNiCrFeMn.meam", "Co Ni Cr Fe Mn", ""),
        (144385, "NbSnTi.meam", "Nb Sn Ti", ""),
        (142925, "NbSn.meam", "Nb Sn", ""),
        (144168, "MoCoNiVFeAlCr.meam", "Mo Co Ni V Fe Al Cr", ""),
        (140809, "MoAl.meam", "Mo Al", ""),
        (140809, "MoCo.meam", "Mo Co", ""),
        (140809, "MoCr.meam", "Mo Cr", ""),
        (140809, "MoFe.meam", "Mo Fe", ""),
        (140809, "MoNi.meam", "Mo Ni", ""),
        (140809, "MoTi.meam", "Mo Ti", ""),
        (140820, "VCu.meam", "V Cu", ""),
        (140820, "VTi.meam", "V Ti", ""),
        (140820, "VMo.meam", "Mo V", ""),
        (140496, "ZrCuH.meam", "Zr Cu H", ""),
        (140496, "CuH.meam", "Cu H", ""),
        (140490, "MgCe.meam", "Mg Ce", ""),
        (140380, "Na.meam", "Na", ""),
        (140380, "NaSn.meam", "Na Sn", ""),
        (140240, "AlCaMg.meam", "Al Ca Mg", ""),
        (140240, "AlZnMg.meam", "Al Zn Mg", ""),
    )
)


def parse_nist_catalog(contents):
    rows = csv.DictReader(StringIO(contents, newline=""))
    required = {"id", "potid", "elements", "pair_style", "status"}
    if not required.issubset(rows.fieldnames or ()):
        raise ValueError("Unexpected NIST catalog format")
    entries = []
    for row in rows:
        if row["pair_style"] != "meam" or row["status"] != "active":
            continue
        record, potential = row["id"], row["potid"]
        if not (RECORD_ID.fullmatch(record or "") and RECORD_ID.fullmatch(potential or "")):
            continue
        try:
            elements = literal_eval(row["elements"] or "[]")
        except (SyntaxError, ValueError):
            continue
        if not isinstance(elements, list) or not elements or not all(
            isinstance(element, str) and ELEMENT.fullmatch(element) for element in elements
        ):
            continue
        url = f"{NIST_ENTRIES}{potential}/{record}.html"
        name = record.partition("--LAMMPS--")[0].replace("--", " · ")
        entries.append(MeamSource(name, frozenset(elements), url, record))
    if not entries:
        raise ValueError("No active MEAM records in NIST catalog")
    return tuple(entries)


def _read_source(url, *, html=False):
    with urlopen(url, timeout=8) as response:
        data = response.read(MAX_SOURCE_BYTES + 1)
    if not data.strip() or len(data) > MAX_SOURCE_BYTES or (not html and data.lstrip().startswith(b"<")):
        raise ValueError("Unexpected MEAM source file contents.")
    return data


def load_nist_catalog():
    return parse_nist_catalog(_read_source(NIST_CATALOG).decode("utf-8-sig"))


def _openkim_archive_files(payload, directory):
    decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=64 * 1024 * 1024)
    payload = decompressor.decompress(payload, max_length=MAX_SOURCE_BYTES + 1)
    if len(payload) > MAX_SOURCE_BYTES or not decompressor.eof:
        raise ValueError("Unexpected MEAM source file contents.")
    files = {}
    with tarfile.open(fileobj=BytesIO(payload), mode="r:") as archive:
        for member in archive:
            path = member.name.removeprefix("./")
            name = path.removeprefix(directory)
            if not member.isfile() or not path.startswith(directory) or not FILENAME.fullmatch(name):
                continue
            if name in files or member.size > MAX_SOURCE_BYTES:
                raise ValueError("Unexpected MEAM source file contents.")
            with archive.extractfile(member) as stream:
                files[name] = stream.read()
    return files


def _postech_pair(source):
    page = _read_source(source.url, html=True).decode("utf-8")
    attachments = {unescape(name): POSTECH + unescape(path) for path, name in POSTECH_ATTACHMENT.findall(page)}
    filenames = source.library, source.name
    try:
        if source.archive:
            with ZipFile(BytesIO(_read_source(attachments[source.archive]))) as archive:
                members = [member for member in archive.infolist() if member.filename in filenames]
                if len(members) != 2 or {member.filename for member in members} != set(filenames) or any(
                    member.file_size > MAX_SOURCE_BYTES for member in members
                ):
                    raise ValueError("Unexpected MEAM source file contents.")
                payloads = tuple(archive.read(name) for name in filenames)
        else:
            payloads = tuple(_read_source(attachments[name]) for name in filenames)
    except (KeyError, BadZipFile) as error:
        raise ValueError("The source does not specify a MEAM library and parameter pair.") from error
    _validate_payloads(payloads, source.order)
    return filenames, source.order, payloads


def _validate_payloads(payloads, order):
    library, parameters = (data.decode("utf-8-sig") for data in payloads)
    validate_meam_pair(library, parameters, order)


def load_openkim_catalog(elements):
    """Search the current OpenKIM index and return its usable file pairs and a failure count."""
    query = {"latest": True, "type": "mo", "driver.kimnum": OPENKIM_MEAM_DRIVER,
             "species": {"$all": sorted(elements)}}
    fields = {"kimcode": 1, "species": 1, "_id": 0}
    url = OPENKIM_QUERY + "?" + urlencode({"database": "obj", "query": json.dumps(query),
                                          "fields": json.dumps(fields), "limit": 0})
    rows = json.loads(_read_source(url))
    if not isinstance(rows, list):
        raise ValueError("Unexpected MEAM source file contents.")
    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        record, species = row.get("kimcode", ""), row.get("species", [])
        if not (isinstance(record, str) and re.fullmatch(r"MEAM_LAMMPS_[A-Za-z0-9_-]+__MO_\d{12}_\d{3}", record)
                and isinstance(species, list) and all(isinstance(item, str) and ELEMENT.fullmatch(item) for item in species)
                and elements <= frozenset(species)):
            continue
        candidates.append(MeamSource(record.split("__", 1)[0].removeprefix("MEAM_LAMMPS_").replace("_", " · "),
                                     frozenset(species), f"{OPENKIM}/id/{record}", record, provider="openkim"))
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_check_openkim_candidate, candidates))
    return tuple(source for source, _ in results if source is not None), sum(failed for _, failed in results)


def _check_openkim_candidate(source):
    try:
        pair = _openkim_pair(source.record_id, source.elements)
    except OSError:
        return None, 1
    return (source if pair is not None else None), 0


@lru_cache(maxsize=64)
def _openkim_pair(record, elements):
    try:
        payload = _read_source(f"{OPENKIM}/download/{record}.txz")
        files = _openkim_archive_files(payload, record + "/")
        cmake = files["CMakeLists.txt"].decode("utf-8")
        # The driver takes the element-order file, library, then parameter file.
        # Spline and library-only models do not use this three-file signature.
        manifest = re.search(rf'\bDRIVER_NAME\s+"MEAM_LAMMPS__MD_{OPENKIM_MEAM_DRIVER}_\d{{3}}"'
                             r'\s+PARAMETER_FILES\s+((?:"[^"]+"\s*)+)\)', cmake)
        if manifest is None:
            return None
        order_file, library, parameters = re.findall(r'"([^"]+)"', manifest[1])
        if len({order_file, library, parameters}) != 3:
            return None
        order = tuple(word for line in files[order_file].decode("utf-8-sig").splitlines()
                      for word in line.partition("#")[0].split())
        if len(order) != len(elements) or set(order) != elements:
            return None
        payloads = files[library], files[parameters]
        _validate_payloads(payloads, order)
    except (KeyError, ValueError, tarfile.TarError, lzma.LZMAError, EOFError):
        return None
    return (library, parameters), order, payloads


def _nist_pair(source):
    prefix = f"{NIST_ARCHIVE}/{source.record_id}"
    payload = _read_source(prefix + ".json")
    try:
        record = json.loads(payload)["potential-LAMMPS"]
        terms = record["pair_coeff"]["term"]
        library, parameters = terms[0]["file"], terms[2]["file"]
        order = tuple(terms[1]["option"].split())
        atoms = record["atom"]
        if isinstance(atoms, dict):
            atoms = [atoms]
        aliases = {atom["element"]: atom.get("symbol") or atom["element"] for atom in atoms
                   if atom["element"] in source.elements}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
        raise ValueError("The source does not specify a MEAM library and parameter pair.") from error
    return prefix + "/", library, parameters, order, aliases


def download_meam_source(source, project):
    """Publish both files together in a new directory under the chosen project."""
    if not project.is_dir():
        raise ValueError("Choose an existing project folder.")
    if not RECORD_ID.fullmatch(source.record_id):
        raise ValueError("The source does not specify a MEAM library and parameter pair.")
    aliases = dict(source.aliases)
    if source.provider == "postech":
        filenames, order, payloads = _postech_pair(source)
    elif source.provider == "openkim":
        pair = _openkim_pair(source.record_id, source.elements)
        if pair is None:
            raise ValueError("The source does not specify a MEAM library and parameter pair.")
        filenames, order, payloads = pair
    else:
        if source.library:
            prefix, library, parameters = LAMMPS_DOWNLOADS, source.library, source.name
            order = source.order
        else:
            prefix, library, parameters, order, aliases = _nist_pair(source)
        filenames = (library, parameters)
        payloads = None
    library, parameters = filenames
    if (not all(isinstance(name, str) and FILENAME.fullmatch(name) and not name.endswith(".")
                and name.split(".")[0].upper() not in WINDOWS_DEVICES for name in filenames)
            or library.casefold() == parameters.casefold()):
        raise ValueError("The source does not specify a MEAM library and parameter pair.")
    symbols = {aliases.get(element, element) for element in source.elements}
    if (not all(isinstance(symbol, str) and MEAM_SYMBOL.fullmatch(symbol) for symbol in order)
            or not symbols.issubset(order) or len(symbols) != len(source.elements)
            or len(set(order)) != len(order)):
        raise ValueError("The source does not specify a usable MEAM element order.")
    if payloads is None:
        payloads = [_read_source(prefix + quote(name, safe="")) for name in filenames]
    parent = project / "meam-potentials"
    if not parent.resolve().is_relative_to(project.resolve()):
        raise ValueError("The MEAM folder is outside the project folder.")
    parent.mkdir(exist_ok=True)
    target = parent / f"{source.record_id}-{uuid4().hex[:12]}"
    with TemporaryDirectory(prefix=".downloading-", dir=parent) as staging:
        pair = Path(staging) / "potential"
        pair.mkdir()
        for name, data in zip(filenames, payloads):
            (pair / name).write_bytes(data)
        pair.rename(target)
    return DownloadedMeam(target / library, target / parameters, order,
                          {element: symbol for element, symbol in aliases.items() if element != symbol})


def matching_sources(catalog, elements):
    selected = frozenset(elements)
    if not selected:
        return []
    return sorted(
        (entry for entry in catalog if selected <= entry.elements),
        key=lambda entry: (len(entry.elements), entry.name, entry.url),
    )
