#!/usr/bin/env python3
"""
Add the placings a National trial's saved results page lists but the database lacks.

The loader skips a trial that already exists, so a parser fix never reaches a
trial that was loaded earlier. Deleting and reloading would drop times and hand
corrections; this only inserts the missing rows and changes no existing row.

Usage (from the repository root):
  py -3 add_missing_national_placements.py                 # preview, writes nothing
  py -3 add_missing_national_placements.py --year 2026
  py -3 add_missing_national_placements.py --year 2026 --apply   # insert its missing rows
"""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys

from populate_trialresults_fixed import (
    canonical_trial_match_key,
    get_connection,
    get_next_ids_from_db,
    get_next_placement_times_id,
    get_or_create_division,
    get_or_create_dog,
    get_or_create_owner,
    parse_trial_source_file,
)
from normalize_trialresults_data import owners_compatible_for_dog_merge
from verify_trial_normalization import (
    _ANCHORED_STAGES,
    db_rows_for_trial,
    expected_rows_from_source,
    find_or_create_trial_class,
    pair_rows,
)

DEFAULT_YEARS = (2024, 2025, 2026)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def find_national_trial(cursor, year: int) -> tuple[int, str]:
    """Return (TrialListID, TrialName) of the one JRTCA National for this year."""
    want = canonical_trial_match_key(f"{year} JRTCA National Trial", year)
    cursor.execute(
        "SELECT TrialListID, TrialName FROM [sResults].[TrialList] WHERE Year = ?", year,
    )
    found = [
        (row[0], row[1]) for row in cursor.fetchall()
        if canonical_trial_match_key(row[1] or "", year) == want
    ]
    if len(found) != 1:
        raise SystemExit(f"{year}: expected one JRTCA National trial, found {found}")
    return found[0]


def load_source(year: int) -> list[dict]:
    path = os.path.join(BASE_DIR, str(year), f"{year} JRTCA National Trial.html")
    with contextlib.redirect_stdout(io.StringIO()):
        _info, placements, error = parse_trial_source_file(path, year, quiet=True)
    if error or not placements:
        raise SystemExit(f"{path}: {error or 'no placings parsed'}")
    rows, _unstable = expected_rows_from_source(placements)
    for row, placement in zip(rows, placements):
        row["entries"] = placement.entries
        row["time"] = placement.time
        row["source_division"] = placement.division
    return rows


def compare(source: list[dict], stored: list[dict]):
    """Return (missing, uncertain, extra, dog_ids).

    A placing is missing only when nothing in the database could be it. One that
    pairs only loosely, such as the same dog under another class name, is uncertain and is
    reported but never inserted. dog_ids lists, per dog name, the (owner, DogID)
    this trial already uses, so merged or renamed dogs are reused.
    """
    pairs, unmatched_source, unmatched_db = pair_rows(source, stored)
    dog_ids: dict[str, list[tuple[str, int]]] = {}
    uncertain = []
    for src_idx, db_idx, stage in pairs:
        src, row = source[src_idx], stored[db_idx]
        if stage not in _ANCHORED_STAGES:
            uncertain.append((src, row))
        elif stage == 0 and row["dog_id"]:
            dog_ids.setdefault(src["dog_key"], []).append((src["owner"], row["dog_id"]))
    return (
        [source[i] for i in unmatched_source],
        uncertain,
        [stored[i] for i in unmatched_db],
        dog_ids,
    )


def find_dog(cursor, row: dict, dog_ids: dict) -> int | None:
    """DogID this trial, or failing that the database, already has for the dog."""
    known = dog_ids.get(row["dog_key"], [])
    for owner, dog_id in known:
        if owner == row["owner"]:
            return dog_id
    # The page spells one owner two ways ("Nancy Bennett", "Nancy Bennet/Chris Rizzo").
    for owner, dog_id in known:
        if owners_compatible_for_dog_merge(owner, row["owner"]):
            return dog_id
    cursor.execute(
        """
        SELECT d.DogID FROM [sResults].[Dog] d
        JOIN [sResults].[Owner] o ON o.OwnerID = d.OwnerID
        WHERE d.DogName = ? AND o.OwnerName = ?
        """,
        row["dog"], row["owner"],
    )
    found = cursor.fetchone()
    return found[0] if found else None


def find_or_create_class(cursor, class_name: str, division_id: int) -> int:
    """Use the name as normalization stores it; get_or_create_class rewrites 12½ to 12 1/2."""
    cursor.execute(
        "SELECT ClassID FROM [sResults].[Class] WHERE ClassName = ? AND DivisionID = ?",
        class_name, division_id,
    )
    found = cursor.fetchone()
    if not found:
        cursor.execute(
            "INSERT INTO [sResults].[Class] (ClassName, DivisionID) "
            "OUTPUT INSERTED.ClassID VALUES (?, ?)",
            class_name, division_id,
        )
        found = cursor.fetchone()
    return found[0]


def insert_missing(conn, trial_id: int, missing: list[dict], dog_ids: dict) -> None:
    cursor = conn.cursor()
    _trial, _trialclass, placement_id = get_next_ids_from_db(conn)
    times_id = get_next_placement_times_id(conn)
    for row in missing:
        division_id = get_or_create_division(cursor, row["source_division"], row["class_name"])
        class_id = find_or_create_class(cursor, row["class_name"], division_id)
        trialclass_id = find_or_create_trial_class(cursor, trial_id, class_id, row["entries"])
        dog_id = find_dog(cursor, row, dog_ids)
        if not dog_id:
            dog_id = get_or_create_dog(
                cursor, row["dog"], get_or_create_owner(cursor, row["owner"]),
            )
        cursor.execute(
            """
            INSERT INTO [sResults].[TrialPlacements]
                (TrialPlacementsID, TrialListID, TrialClassID, DogID, Result)
            VALUES (?, ?, ?, ?, ?)
            """,
            placement_id, trial_id, trialclass_id, dog_id, row["result"],
        )
        if row["time"]:
            cursor.execute(
                """
                INSERT INTO [sResults].[TrialPlacements_Times]
                    (TrialPlacements_TimesID, TrialPlacementsID, Time)
                VALUES (?, ?, ?)
                """,
                times_id, placement_id, row["time"],
            )
            times_id += 1
        placement_id += 1


def describe(row: dict) -> str:
    dog, owner = row.get("dog", row.get("dog_name")), row.get("owner", row.get("owner_name"))
    return f"{row['class_name']} | {row['result']} | {dog} | {owner}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--year", type=int, action="append", help="National year (repeatable)")
    parser.add_argument("--apply", action="store_true", help="Insert the missing placings")
    args = parser.parse_args()
    if args.apply and not args.year:
        parser.error("--apply needs --year; read that year's preview first")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    conn = get_connection()
    try:
        cursor = conn.cursor()
        for year in args.year or DEFAULT_YEARS:
            trial_id, name = find_national_trial(cursor, year)
            source = load_source(year)
            stored = db_rows_for_trial(cursor, trial_id)
            missing, uncertain, extra, dog_ids = compare(source, stored)
            print(
                f"\n{name} (TrialListID {trial_id}): page {len(source)}, "
                f"database {len(stored)}, missing {len(missing)}, "
                f"uncertain {len(uncertain)}, only in database {len(extra)}"
            )
            for row in missing:
                known = "" if find_dog(cursor, row, dog_ids) else "  [new dog record]"
                print(f"  + {describe(row)}{known}")
            for src, row in uncertain:
                print(f"  ? page: {describe(src)}\n    database: {describe(row)}")
            for row in extra:
                print(f"  - only in database: {describe(row)}")
            if args.apply and missing:
                insert_missing(conn, trial_id, missing, dog_ids)
                after = len(db_rows_for_trial(cursor, trial_id))
                if after != len(stored) + len(missing):
                    raise RuntimeError(f"{year}: expected {len(stored) + len(missing)} rows, have {after}")
                print(f"  inserted {len(missing)}; database will hold {after}")
        if args.apply:
            conn.commit()
            print("\nCommitted.")
        else:
            print("\nPreview only, nothing was written.")
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
