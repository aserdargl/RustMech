"""Build a reproducible Atomsk/LAMMPS job package for the ESEN runner."""

from dataclasses import asdict, dataclass, replace
from fractions import Fraction
import json
from math import asin, degrees, floor, isfinite, prod, sqrt
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from esen_md_protocol import ANALYSIS, CNA_CUTOFF, ENTRY, INITIAL, RESTART, RESUME


ELEMENT = re.compile(r"[A-Z][a-z]?")
MEAM_SYMBOL = re.compile(r"[A-Za-z][A-Za-z0-9_+-]*")
MEAM_INDEX = re.compile(r"^\w+\s*\(\s*(\d+(?:\s*,\s*\d+)*)\s*\)\s*=")
MAX_ATOMS = 10_000_000
MAX_GRAINS = 256
PLAN_METADATA = "model.json"
PLAN_FILES = (PLAN_METADATA, ENTRY, "analiz.inc", "kosu.inc", RESTART, "atomsk.log")
REQUIRED_PACKAGE_FILES = (*PLAN_FILES[:-1], "structure.lmp",
                          "meam_kutuphane.meam", "meam_parametreler.meam")


def read_plan(folder):
    """Read the manifest of a complete existing MD preparation package."""
    missing = [name for name in REQUIRED_PACKAGE_FILES if not (folder / name).is_file()]
    if missing:
        raise ValueError(", ".join(missing))
    with (folder / PLAN_METADATA).open(encoding="utf-8") as source:
        data = json.loads(source.read(65_537))
    if (not isinstance(data, dict)
            or not all(type(data.get(key)) is int for key in ("atoms", "temperature", "grains"))
            or not all(isinstance(data.get(key), list) and data[key]
                       and all(isinstance(symbol, str) and pattern.fullmatch(symbol) for symbol in data[key])
                       for key, pattern in (("elements", ELEMENT), ("meam_order", MEAM_SYMBOL)))
            or not isinstance(data.get("counts"), list)
            or len(data["counts"]) != len(data["elements"])
            or not all(type(count) is int and count > 0 for count in data["counts"])
            or sum(data["counts"]) != data["atoms"]):
        raise ValueError(PLAN_METADATA)
    return data


@dataclass(frozen=True)
class Model:
    requested_box_angstrom: tuple[float, float, float]
    estimated_atoms: int
    repeats: tuple[int, ...]
    elements: tuple[str, ...]
    counts: tuple[int, ...]
    lattice: float
    temperature: int
    seed: int
    grains: int
    percentages: tuple[Fraction, ...]

    @property
    def atoms(self):
        return sum(self.counts)

    @property
    def box(self):
        if self.grains == 1:
            return tuple(self.lattice * repeat for repeat in self.repeats)
        return self.requested_box_angstrom


def _alloy_counts(atoms, percentages):
    ideal = [atoms * part / 100 for part in percentages]
    counts = [int(part) for part in ideal]
    by_remainder = sorted(range(len(counts)), key=lambda i: ideal[i] - counts[i], reverse=True)
    for index in by_remainder[:atoms - sum(counts)]:
        counts[index] += 1
    if not all(counts):
        raise ValueError("Bu hücrede her element için en az bir atom bulunmalı.")
    return tuple(counts)


def plan_model(composition, dimensions_angstrom, lattice, temperature, seed, *, grains=1):
    """Plan a periodic BCC crystal from requested box dimensions in ångströms."""
    entries = [part.strip().split(":") for part in composition.split(",")]
    elements = tuple(entry[0].strip() for entry in entries)
    if (any(not ELEMENT.fullmatch(element) for element in elements)
            or len(set(elements)) != len(elements)):
        raise ValueError("Elementleri virgülle ayırın ve her sembolü bir kez yazın.")
    if {len(entry) for entry in entries} == {1}:
        fractions = [Fraction(100, len(entries))] * len(entries)
    elif {len(entry) for entry in entries} == {2}:
        try:
            fractions = [Fraction(entry[1].strip().rstrip("%")) for entry in entries]
        except (ValueError, ZeroDivisionError) as error:
            raise ValueError("Bileşimi Hf:20, Nb:20 biçiminde yazın.") from error
        if any(part <= 0 for part in fractions) or sum(fractions) != 100:
            raise ValueError("Atom yüzdeleri pozitif olmalı ve toplamı 100 olmalı.")
    else:
        raise ValueError("Yüzde belirtecekseniz her elementin yüzdesini yazın.")
    box = tuple(dimensions_angstrom)
    if (len(box) != 3 or not isfinite(lattice) or lattice <= 0
            or any(not isfinite(edge) or edge < lattice for edge in box)):
        raise ValueError("Each box dimension must be at least one lattice parameter.")
    if temperature < 1 or not 1 <= seed <= 900_000_000:
        raise ValueError("Sıcaklığı ve rastgele tohumu kontrol edin.")
    if not 1 <= grains <= MAX_GRAINS:
        raise ValueError("Check the grain count.")
    if grains > 1 and min(box) <= lattice:
        raise ValueError("For a 3D polycrystal, each box dimension must exceed one lattice parameter.")

    cell_lengths = tuple(edge / lattice for edge in box)
    if max(cell_lengths) > MAX_ATOMS:
        raise ValueError("The box exceeds the supported atom count.")
    repeats = tuple(floor(length + 0.5) for length in cell_lengths) if grains == 1 else ()
    atoms = 2 * prod(repeats) if repeats else round(2 * prod(cell_lengths))
    if atoms > MAX_ATOMS:
        raise ValueError("The box exceeds the supported atom count.")
    if atoms < 2 * grains:
        raise ValueError("Increase the box dimensions or reduce the grain count.")
    return Model(box, atoms, repeats, elements, _alloy_counts(atoms, fractions), lattice,
                 temperature, seed, grains, tuple(fractions))


def _grain_nodes(model):
    random_nodes = random.Random(model.seed)
    lines = ["box " + " ".join(f"{edge:.12g}" for edge in model.box)]
    for _ in range(model.grains):
        position = [random_nodes.random() * edge for edge in model.box]
        # Atomsk applies X, Y, Z rotations. Uniform sin(Y) samples uniform orientations.
        angles = [random_nodes.uniform(0, 360), degrees(asin(random_nodes.uniform(-1, 1))),
                  random_nodes.uniform(0, 360)]
        lines.append("node " + " ".join(f"{value:.12g}" for value in (*position, *angles)))
    return "\n".join(lines) + "\n"


def meam_order(text, elements):
    order = tuple(text.replace(",", " ").split())
    if (any(not MEAM_SYMBOL.fullmatch(element) for element in order)
            or len(set(order)) != len(order) or not set(elements).issubset(order)):
        raise ValueError("Check that the MEAM order includes each alloy element with a distinct symbol.")
    return order


def documented_meam_order(library, parameters):
    """Read the documented pair_coeff order when the potential gives one."""
    orders = set()
    for path in (library, parameters):
        if not path.is_file():
            continue
        with path.open(encoding="utf-8-sig", errors="replace") as source:
            for line in source:
                if not (line := line.lstrip()).startswith("#"):
                    continue
                fields = line[1:].split()
                if fields[:3] != ["pair_coeff", "*", "*"]:
                    continue
                order = []
                for field in fields[4:]:
                    if not ELEMENT.fullmatch(field):
                        break
                    order.append(field)
                if order and len(fields) >= len(order) + 6:
                    orders.add(tuple(order))
    return " ".join(next(iter(orders))) if len(orders) == 1 else ""


def _meam_masses(library, parameters, order):
    return validate_meam_pair(library.read_text(encoding="utf-8-sig"),
                              parameters.read_text(encoding="utf-8-sig"), order)


def validate_meam_pair(library, parameters, order):
    """Validate MEAM file contents and return the masses and cutoff used by the MD input."""
    tokens = shlex.split(library, comments=True)
    masses = {}
    if not tokens or len(tokens) % 19:
        raise ValueError("MEAM kütüphanesinde 19 alanlı element kayıtları bekleniyor.")
    for offset in range(0, len(tokens), 19):
        element = tokens[offset]
        if element in order and element not in masses:
            mass = float(tokens[offset + 4])
            if not isfinite(mass) or mass <= 0:
                raise ValueError(f"MEAM kütüphanesindeki atom kütlesi geçersiz: {element}")
            masses[element] = mass
    if missing := set(order).difference(masses):
        raise ValueError(f"MEAM kütüphanesinde bulunamayan elementler: {', '.join(sorted(missing))}")
    assignments = [line.split("#", 1)[0].strip()
                   for line in parameters.splitlines()]
    if not any("=" in line for line in assignments):
        raise ValueError("MEAM parametre dosyasında parametre ataması bulunamadı.")
    cutoff = 4.0  # LAMMPS default MEAM rc.
    for line in assignments:
        if match := MEAM_INDEX.match(line):
            if any(not 1 <= int(index) <= len(order) for index in match[1].split(",")):
                raise ValueError(f"MEAM parametre indeksini element sırasıyla karşılaştırın: {line}")
        if match := re.fullmatch(r"rc\s*=\s*(.+)", line):
            try:
                cutoff = float(match[1])
            except ValueError as error:
                raise ValueError(f"MEAM kesim yarıçapı geçersiz: {line}") from error
    if not isfinite(cutoff) or cutoff < CNA_CUTOFF:
        raise ValueError(f"MEAM kesim yarıçapı (rc = {cutoff:g} Å), E20 CNA kesim yarıçapını "
                         f"({CNA_CUTOFF:g} Å) karşılamıyor. Bu potansiyel E20 şablonuyla kullanılamaz.")
    return masses, cutoff


def _assign_alloy(source, destination, model, masses):
    with source.open(encoding="ascii") as original, destination.open("w", encoding="ascii") as output:
        header = []
        for line in original:
            if line.strip() == "Masses":
                break
            header.append(line)
        header = "".join(header)
        declared = re.search(r"^\s*(\d+)\s+atoms\s*$", header, re.MULTILINE)
        atoms = int(declared[1]) if declared else 0
        if not 2 <= atoms <= MAX_ATOMS or (model.grains == 1 and atoms != model.atoms):
            raise ValueError("Atomsk çıktısındaki atom sayısı beklenen değerle uyuşmuyor.")
        counts = _alloy_counts(atoms, model.percentages)
        types = bytearray()
        for atom_type, count in enumerate(counts, 1):
            types.extend(bytes([atom_type]) * count)
        random.Random(model.seed).shuffle(types)
        header, replaced = re.subn(r"^[ \t]*1[ \t]+atom types[ \t]*$", f"{len(masses)} atom types",
                                   header, flags=re.MULTILINE)
        if replaced != 1:
            raise ValueError("Atomsk çıktısında tek atom tipli başlangıç yapısı bekleniyor.")
        output.write(header)
        output.write("\nMasses\n\n")
        for atom_type, (element, mass) in enumerate(masses.items(), 1):
            output.write(f"{atom_type} {mass:.16g} # {element}\n")
        if not any(line.strip() == "Atoms # atomic" for line in original):
            raise ValueError("Atomsk çıktısında Atoms # atomic bölümü yok.")
        output.write("\nAtoms # atomic\n\n")
        count = 0
        for line in original:
            if not line.strip():
                continue
            atom = line.split()
            count += 1
            if len(atom) != 5 or count > atoms or int(atom[0]) != count or atom[1] != "1":
                raise ValueError("Atomsk çıktısında beklenmeyen atom satırı.")
            output.write(f"{count} {types[count - 1]} {' '.join(atom[2:])}\n")
        if count != atoms:
            raise ValueError("Atomsk çıktısındaki atom tablosu eksik.")
    return replace(model, counts=counts)


def atomsk_executable():
    if executable := shutil.which("atomsk"):
        return executable
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        if folder := os.environ.get(key):
            executable = Path(folder) / "Atomsk" / "atomsk.exe"
            if executable.is_file():
                return str(executable)
    raise ValueError("Atomsk bulunamadı. Yerel Atomsk kurulumunu veya PATH ayarını kontrol edin.")


def _run_atomsk(arguments, scratch, output):
    try:
        result = subprocess.run(arguments, cwd=scratch, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise ValueError("Atomsk yapı üretimini 5 dakika içinde tamamlayamadı.") from error
    log = result.stdout.decode(errors="replace")
    if result.returncode or not (scratch / output).is_file():
        raise ValueError(f"Atomsk yapı üretemedi.\n{log[-2000:]}")
    return log


def prepare_job(parent, model, library, parameters, order, executable, *, aliases=None):
    """Publish the package only after Atomsk and input validation both succeed."""
    aliases = aliases or {}
    atom_symbols = tuple(aliases.get(element, element) for element in model.elements)
    if len(set(atom_symbols)) != len(atom_symbols):
        raise ValueError("Each alloy element needs a distinct MEAM symbol.")
    meam_order(" ".join(order), atom_symbols)
    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".preparing-", dir=parent) as staging:
        scratch = Path(staging)
        package = scratch / "package"
        package.mkdir()
        library = Path(shutil.copyfile(library, package / "meam_kutuphane.meam"))
        parameters = Path(shutil.copyfile(parameters, package / "meam_parametreler.meam"))
        masses, cutoff = _meam_masses(library, parameters, order)
        raw = "atomsk.lmp"
        create = [executable, "--create", "bcc", str(model.lattice), model.elements[0]]
        if model.grains == 1:
            log = _run_atomsk([*create, "-duplicate", *map(str, model.repeats), raw], scratch, raw)
        else:
            nodes = package / "grain-nodes.txt"
            nodes.write_text(_grain_nodes(model), encoding="ascii", newline="\n")
            log = _run_atomsk([*create, "seed.xsf"], scratch, "seed.xsf")
            # Remove close contacts at grain boundaries using 65% of BCC nearest-neighbor spacing.
            overlap_distance = f"{0.65 * sqrt(3) / 2 * model.lattice:.12g}"
            log += _run_atomsk([executable, "--polycrystal", "seed.xsf", "package/grain-nodes.txt", raw,
                                "-wrap", "-remove-doubles", overlap_distance], scratch, raw)
        model = _assign_alloy(scratch / raw, package / "structure.lmp", model,
                              {element: masses[symbol] for element, symbol in zip(model.elements, atom_symbols)})
        # Use the existing E20 protocol for every composition in this template.
        run_variables = (f"variable T index {model.temperature}\n"
                         f"variable tohum index {model.seed}\n"
                         "variable cikti_oneki index md-bcc\n")
        analysis = ANALYSIS.replace("@MEAM_ORDER@", " ".join(order))
        analysis = analysis.replace("@MEAM_MAP@", " ".join(atom_symbols))
        analysis = analysis.replace("@ATOM_TYPES@", " ".join(model.elements))
        # CNA needs the force cutoff plus skin to exceed twice its own cutoff.
        skin = max(3.0, 2 * CNA_CUTOFF - cutoff + 0.1)
        analysis = analysis.replace("@NEIGHBOR_SKIN@", f"{skin:.1f}")
        for filename, content in ((ENTRY, INITIAL), (RESTART, RESUME), ("kosu.inc", run_variables),
                                  ("analiz.inc", analysis), ("atomsk.log", log)):
            (package / filename).write_text(content, encoding="utf-8", newline="\n")
        metadata = dict(asdict(model), atoms=model.atoms, box_angstrom=model.box,
                        percentages=[str(part) for part in model.percentages],
                        meam_order=order, protocol="e20-bcc-tension-cna-v1")
        (package / PLAN_METADATA).write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        return package.rename(parent / f"md-bcc-{model.temperature}K-{uuid4().hex[:12]}")
