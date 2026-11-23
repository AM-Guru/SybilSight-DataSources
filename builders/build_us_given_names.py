#!/usr/bin/env python3
"""Build ``us-given-names``: every US given name, ordered by how common it is, by gender.

Source: the US Social Security Administration's national baby-names data
(https://www.ssa.gov/oact/babynames/limits.html, "National data", names.zip):
one ``yobYYYY.txt`` per year since 1880, each line ``Name,F|M,births``, for
every name given to at least five babies of that sex that year. It is a US
government work in the public domain.

ssa.gov refuses scripted downloads, so download names.zip in a browser and
pass its path:

    python3 builders/build_us_given_names.py --source ~/Downloads/names.zip

Table ``given_name`` has one row per name and sex. Spellings that differ only
in punctuation, accents or capitals count as one name, so each ``name_key``
has a single spelling:

* ``births`` — total births since 1880, the measure of how common it is;
* ``rank`` — the name's place among all names, by births of both sexes
  together (1 = most common; the same for both rows of a name);
* ``gender_rank`` — its place among names of that sex;
* ``share`` — this sex's share of the name's births, so a mostly-female name
  given to some boys is still known to be mostly female;
* ``first_year`` / ``last_year`` / ``peak_year`` — when it was given.

The app uses it to order "did you mean" lists for a misheard name, most
common first, and bundles it, so it works offline from first launch.
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import log, name_key, new_container, package, write_meta  # noqa: E402

DATASET_ID = "us-given-names"
YEAR_FILE = re.compile(r"^yob(\d{4})\.txt$")


def read_years(source: Path) -> dict[tuple[str, str], dict]:
    totals: dict[tuple[str, str], dict] = defaultdict(lambda: {"births": 0, "first": 9999, "last": 0,
                                                               "peak": 0, "peak_births": 0})
    years = 0
    with zipfile.ZipFile(source) as archive:
        for member in sorted(archive.namelist()):
            match = YEAR_FILE.match(Path(member).name)
            if not match:
                continue
            year = int(match.group(1))
            years += 1
            for raw in archive.read(member).decode("ascii").splitlines():
                parts = raw.strip().split(",")
                if len(parts) != 3:
                    continue
                name, sex, count = parts[0], parts[1], int(parts[2])
                if sex not in ("F", "M") or not name.isalpha():
                    continue
                entry = totals[(name, sex)]
                entry["births"] += count
                entry["first"] = min(entry["first"], year)
                entry["last"] = max(entry["last"], year)
                if count > entry["peak_births"]:
                    entry["peak"], entry["peak_births"] = year, count
    if years < 100:
        raise SystemExit(f"{source} holds {years} year files; expected the full national set")
    log(f"read {years} years, {len(totals):,} name/sex pairs")
    return totals


def merge_spellings(totals: dict[tuple[str, str], dict]) -> dict[tuple[str, str], dict]:
    """One name per name key: spellings that differ only in punctuation, accents
    or capitals ("Jo-Ann", "JoAnn", "Joann") are one spoken name. SSA records
    letters only, so this rarely merges anything, but it keeps the guarantee
    whatever the source holds. The spelling with the most births of either sex
    is kept for both of the name's rows."""
    spelling_births: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for (name, _), entry in totals.items():
        spelling_births[name_key(name)][name] += entry["births"]
    spelling = {key: max(counts.items(), key=lambda item: (item[1], item[0]))[0]
                for key, counts in spelling_births.items()}
    merged: dict[tuple[str, str], dict] = {}
    for (name, sex), entry in totals.items():
        key = (spelling[name_key(name)], sex)
        into = merged.get(key)
        if into is None:
            merged[key] = dict(entry)
            continue
        into["births"] += entry["births"]
        into["first"] = min(into["first"], entry["first"])
        into["last"] = max(into["last"], entry["last"])
        if entry["peak_births"] > into["peak_births"]:
            into["peak"], into["peak_births"] = entry["peak"], entry["peak_births"]
    if len(merged) < len(totals):
        log(f"merged {len(totals) - len(merged):,} spelling variants")
    return merged


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True, help="SSA national names.zip")
    args = parser.parse_args()
    totals = merge_spellings(read_years(args.source.expanduser()))

    by_name: dict[str, int] = defaultdict(int)
    for (name, _), entry in totals.items():
        by_name[name] += entry["births"]
    overall = {name: index + 1 for index, (name, _) in
               enumerate(sorted(by_name.items(), key=lambda item: (-item[1], item[0])))}
    gender_rank: dict[tuple[str, str], int] = {}
    for sex in ("F", "M"):
        ranked = sorted(((name, entry["births"]) for (name, s), entry in totals.items() if s == sex),
                        key=lambda item: (-item[1], item[0]))
        for index, (name, _) in enumerate(ranked):
            gender_rank[(name, sex)] = index + 1

    rows = [(name, name_key(name), sex, entry["births"], overall[name], gender_rank[(name, sex)],
             round(entry["births"] / by_name[name], 4), entry["first"], entry["last"], entry["peak"])
            for (name, sex), entry in totals.items()]
    rows.sort(key=lambda row: (row[4], row[2]))

    with new_container(DATASET_ID) as connection:
        connection.executescript(
            """
            CREATE TABLE given_name (
                name TEXT NOT NULL,
                name_key TEXT NOT NULL,
                gender TEXT NOT NULL,
                births INTEGER NOT NULL,
                rank INTEGER NOT NULL,
                gender_rank INTEGER NOT NULL,
                share REAL NOT NULL,
                first_year INTEGER NOT NULL,
                last_year INTEGER NOT NULL,
                peak_year INTEGER NOT NULL,
                PRIMARY KEY (name, gender)
            ) WITHOUT ROWID;
            CREATE INDEX given_name_key ON given_name (name_key);
            CREATE INDEX given_name_rank ON given_name (rank);
            CREATE INDEX given_name_gender_rank ON given_name (gender, gender_rank);
            """
        )
        connection.executemany("INSERT INTO given_name VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        write_meta(
            connection, DATASET_ID,
            source="US Social Security Administration national baby-names data (names.zip)",
            license="Public domain (US government work)",
            record_count=len(rows),
            distinct_names=len(by_name),
            first_year=min(r[7] for r in rows),
            last_year=max(r[8] for r in rows),
        )
    log(f"{len(rows):,} rows, {len(by_name):,} distinct names")
    package(DATASET_ID)


if __name__ == "__main__":
    main()
