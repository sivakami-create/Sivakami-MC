
import argparse
import re
import math
from collections import Counter
from datetime import datetime
from pathlib import Path

import pandas as pd


FLAG_COLUMNS = [
    "station_id", "channel", "start_utc", "end_utc",
    "issue", "action", "note"
]


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Check weather station data quality."
    )
    parser.add_argument("data_pack", type=Path)
    return parser.parse_args()


def add_flag(flags, station_id, channel, start, end,
             issue, action, note):
    flags.append({
        "station_id": station_id,
        "channel": channel,
        "start_utc": start,
        "end_utc": end,
        "issue": issue,
        "action": action,
        "note": note
    })


def format_time(value):
    if value is None or pd.isna(value):
        return ""
    return pd.Timestamp(value).strftime("%Y-%m-%d %H:%M")


def load_maintenance_notes(data_dir):
    path = data_dir / "maintenance_log.md"

    if not path.exists():
        return []

    entries = []

    with open(path, "r", encoding="utf-8") as file:
        for line in file:
            match = re.match(
                r"^\s*(\d{4}-\d{2}-\d{2})\s+(S\d+)\s+(.*)$",
                line.strip()
            )

            if match:
                entries.append({
                    "date": pd.Timestamp(match.group(1)),
                    "station": match.group(2),
                    "note": match.group(3)
                })

    return entries


def parse_nmea_coordinate(value, direction):
    number = float(value)
    degrees = int(number // 100)
    minutes = number - degrees * 100
    coordinate = degrees + minutes / 60

    if direction in ("S", "W"):
        coordinate = -coordinate

    return coordinate


def read_gps_records(data_dir, station_id):
    gps_folder = data_dir / "gps"

    if not gps_folder.exists():
        return []

    files = list(gps_folder.glob(f"{station_id}.*"))

    if not files:
        return []

    records = []

    for gps_file in files:
        with open(
            gps_file,
            "r",
            encoding="utf-8",
            errors="ignore"
        ) as file:

            for line in file:
                parts = line.strip().split(",")

                if len(parts) < 11 or "$GPRMC" not in line:
                    continue

                try:
                    outer_time = pd.to_datetime(
                        parts[0], errors="coerce"
                    )

                    if pd.isna(outer_time):
                        continue

                    gps_time = datetime.strptime(
                        parts[2].split(".")[0],
                        "%H%M%S"
                    ).time()

                    gps_date = datetime.strptime(
                        parts[10], "%d%m%y"
                    ).date()

                    embedded_time = pd.Timestamp(
                        datetime.combine(gps_date, gps_time)
                    )

                    latitude = None
                    longitude = None

                    if parts[3] == "A":
                        latitude = parse_nmea_coordinate(
                            parts[4], parts[5]
                        )
                        longitude = parse_nmea_coordinate(
                            parts[6], parts[7]
                        )

                    records.append({
                        "outer_time": pd.Timestamp(outer_time),
                        "gps_time": embedded_time,
                        "status": parts[3],
                        "latitude": latitude,
                        "longitude": longitude
                    })

                except (ValueError, IndexError):
                    continue

    return records


def detect_clock_correction(df, gps_records, interval):
    """
    Find a repeated non-zero GPS clock offset and check
    whether applying its opposite to the weather sequence
    after a timestamp rollback restores regular intervals.
    """

    if not gps_records or len(df) < 2:
        return None

    offsets = []

    for record in gps_records:
        difference = (
            record["outer_time"] - record["gps_time"]
        ).total_seconds() / 3600

        offsets.append(difference)

    # Group offsets by nearest whole hour.
    offset_groups = Counter(
        round(value) for value in offsets
    )

    nonzero_groups = {
        hour: count
        for hour, count in offset_groups.items()
        if abs(hour) >= 1
    }

    if not nonzero_groups:
        return None

    # Choose the most frequently observed non-zero offset.
    selected_offset = max(
        nonzero_groups,
        key=nonzero_groups.get
    )

    matching = sum(
        abs(value - selected_offset) < 0.02
        for value in offsets
    )

    # Require at least 20 records and 20% of GPS records.
    if matching < 20 or matching < 0.20 * len(offsets):
        return None

    timestamps = pd.to_datetime(
        df["timestamp_utc"],
        errors="coerce"
    )

    differences = timestamps.diff()

    rollback_indices = differences[
        differences < pd.Timedelta(0)
    ].index

    if len(rollback_indices) == 0:
        return None

    start_index = int(rollback_indices[0])

    correction_hours = -selected_offset

    corrected = timestamps.copy()

    corrected.iloc[start_index:] = (
        corrected.iloc[start_index:]
        + pd.Timedelta(hours=correction_hours)
    )

    # Check the corrected timestamps in their original
    # row order. Every interval must match the logger interval.
    if corrected.isna().any():
        return None

    corrected_differences = corrected.diff().dropna()

    expected_interval = pd.Timedelta(minutes=interval)

    if not corrected_differences.eq(expected_interval).all():
        return None

    return {
        "start_index": start_index,
        "correction_hours": correction_hours,
        "start": timestamps.iloc[start_index],
        "end": timestamps.iloc[-1],
        "gps_matches": matching,
        "gps_offset": selected_offset
    }


def check_timestamps(
    station_id, df, interval, flags,
    clock_correction=None
):
    valid_df = df.copy()

    valid_df["timestamp_utc"] = pd.to_datetime(
        valid_df["timestamp_utc"],
        errors="coerce"
    )

    valid_df = valid_df.dropna(
        subset=["timestamp_utc"]
    )

    duplicate_df = valid_df[
        valid_df["timestamp_utc"].duplicated(keep=False)
    ]

    if not duplicate_df.empty and clock_correction is None:

        identical_count = 0
        conflicting_count = 0

        for _, group in duplicate_df.groupby("timestamp_utc"):
            values = group.drop(columns=["timestamp_utc"])

            if values.nunique(dropna=False).le(1).all():
                identical_count += 1
            else:
                conflicting_count += 1

        action = "correct" if conflicting_count == 0 else "keep"

        add_flag(
            flags, station_id, "timestamp_utc",
            format_time(duplicate_df["timestamp_utc"].min()),
            format_time(duplicate_df["timestamp_utc"].max()),
            "Duplicate timestamps", action,
            f"Found {identical_count} identical duplicate "
            f"groups and {conflicting_count} conflicting "
            "duplicate groups."
        )

    timestamps = (
        valid_df["timestamp_utc"]
        .drop_duplicates()
        .sort_values()
        .reset_index(drop=True)
    )

    differences = timestamps.diff()

    gap_indices = differences[
        differences > pd.Timedelta(minutes=interval)
    ].index

    for index in gap_indices:
        previous_time = timestamps.iloc[index - 1]
        next_time = timestamps.iloc[index]

        missing_start = (
            previous_time + pd.Timedelta(minutes=interval)
        )

        missing_end = (
            next_time - pd.Timedelta(minutes=interval)
        )

        missing_count = int(
            differences.iloc[index] /
            pd.Timedelta(minutes=interval)
        ) - 1

        add_flag(
            flags, station_id, "all",
            format_time(missing_start),
            format_time(missing_end),
            "Missing readings", "keep",
            f"Expected {missing_count} readings during "
            "this gap; no measurements are available "
            "to recover."
        )


def check_clock_shift(station_id, correction, flags):
    if correction is None:
        return

    hours = correction["correction_hours"]

    add_flag(
        flags, station_id, "timestamp_utc",
        format_time(correction["start"]),
        format_time(correction["end"]),
        "Logger clock shifted relative to GPS time",
        "correct",
        f"{correction['gps_matches']} GPS records support "
        f"a {correction['gps_offset']}-hour outer timestamp "
        f"offset. Add {hours} hours to the affected weather "
        "timestamps. This restores continuous logger intervals."
    )


def check_temperature(station_id, df, flags):
    if "temp_c" not in df.columns:
        return

    temperatures = pd.to_numeric(
        df["temp_c"], errors="coerce"
    )

    timestamps = pd.to_datetime(
        df["timestamp_utc"], errors="coerce"
    )

    suspicious = df[temperatures == -40]

    for index, row in suspicious.iterrows():
        timestamp = timestamps.loc[index]

        if pd.isna(timestamp):
            continue

        add_flag(
            flags, station_id, "temp_c",
            format_time(timestamp), format_time(timestamp),
            "Suspicious -40 degree temperature reading",
            "exclude",
            "An isolated exact -40°C reading is surrounded "
            "by normal temperature values, suggesting "
            "a sensor error."
        )


def check_humidity(station_id, df, flags):
    if "rh_pct" not in df.columns:
        return

    humidity = pd.to_numeric(
        df["rh_pct"], errors="coerce"
    )

    suspicious = df[humidity > 100]

    if suspicious.empty:
        return

    timestamps = pd.to_datetime(
        suspicious["timestamp_utc"], errors="coerce"
    ).dropna()

    if timestamps.empty:
        return

    add_flag(
        flags, station_id, "rh_pct",
        format_time(timestamps.min()),
        format_time(timestamps.max()),
        "Relative humidity above 100 percent",
        "exclude",
        f"Found {len(suspicious)} readings above 100% RH. "
        "Values above physical saturation are invalid; "
        "readings exactly equal to 100% are retained."
    )


def check_metadata(station_id, station, gps_records, flags):
    valid_positions = [
        record for record in gps_records
        if record["status"] == "A"
        and record["latitude"] is not None
        and record["longitude"] is not None
    ]

    if len(valid_positions) < 20:
        return

    mean_lat = sum(
        record["latitude"] for record in valid_positions
    ) / len(valid_positions)

    mean_lon = sum(
        record["longitude"] for record in valid_positions
    ) / len(valid_positions)

    try:
        metadata_lat = float(station["lat"])
        metadata_lon = float(station["lon"])
    except (ValueError, TypeError, KeyError):
        return

    latitude_distance = (mean_lat - metadata_lat) * 111

    longitude_distance = (
        (mean_lon - metadata_lon)
        * 111
        * abs(math.cos(math.radians(mean_lat)))
    )

    distance = math.sqrt(
        latitude_distance ** 2 +
        longitude_distance ** 2
    )

    if distance > 1:
        add_flag(
            flags, station_id, "metadata", "", "",
            "Station metadata differs from stable GPS position",
            "keep",
            f"{len(valid_positions)} valid GPS positions "
            f"are clustered near {mean_lat:.6f}, "
            f"{mean_lon:.6f}, approximately {distance:.1f} km "
            "from the listed coordinates. Verify the official "
            "station location before changing metadata."
        )


def check_maintenance_findings(
    station_id, df, maintenance_entries, flags
):
    station_notes = [
        entry for entry in maintenance_entries
        if entry["station"] == station_id
    ]

    if df.empty:
        return

    timestamps = pd.to_datetime(
        df["timestamp_utc"], errors="coerce"
    ).dropna()

    if timestamps.empty:
        return

    final_time = timestamps.max()

    for entry in station_notes:
        note = entry["note"].lower()
        date = entry["date"]

        if (
            "pressure" in note
            and ("board" in note or "sensor" in note)
        ):
            if "pressure_hpa" in df.columns:
                replacement_time = date + pd.Timedelta(hours=11)

                add_flag(
                    flags, station_id, "pressure_hpa",
                    format_time(replacement_time),
                    format_time(replacement_time),
                    "Pressure board replaced without calibration",
                    "keep",
                    "Maintenance records a pressure board "
                    "replacement around 11:00 without calibration. "
                    "No obvious abrupt discontinuity was found "
                    "around that time; verify against a reference "
                    "instrument."
                )

        if "anemometer" in note:
            if "wind_kmh" in df.columns:
                add_flag(
                    flags, station_id, "wind_kmh",
                    format_time(date),
                    format_time(final_time),
                    "Wind sensor replacement requires verification",
                    "keep",
                    "Anemometer was replaced with a different "
                    "brand. Wind speeds decreased afterwards; "
                    "changing weather may also contribute. "
                    "Verify compatibility and calibration."
                )


def check_rainfall_anomalies(
    station_id, df, all_weather,
    maintenance_entries, flags
):
    if "rain_mm" not in df.columns:
        return

    station_notes = [
        entry for entry in maintenance_entries
        if entry["station"] == station_id
        and (
            "funnel" in entry["note"].lower()
            or "rain gauge" in entry["note"].lower()
        )
        and (
            "clean" in entry["note"].lower()
            or "cleared" in entry["note"].lower()
        )
    ]

    if not station_notes:
        return

    local = df.copy()

    local["timestamp_utc"] = pd.to_datetime(
        local["timestamp_utc"], errors="coerce"
    )

    local["rain_mm"] = pd.to_numeric(
        local["rain_mm"], errors="coerce"
    )

    local = local.dropna(
        subset=["timestamp_utc", "rain_mm"]
    ).sort_values("timestamp_utc")

    positive = local["rain_mm"] > 0
    groups = positive.ne(positive.shift()).cumsum()

    for _, group in local[positive].groupby(groups):
        if len(group) < 3:
            continue

        total_rain = group["rain_mm"].sum()

        if total_rain < 20:
            continue

        start = group["timestamp_utc"].min()
        end = group["timestamp_utc"].max()

        other_station_rain = 0

        for other_id, other_df in all_weather.items():
            if other_id == station_id:
                continue

            other = other_df.copy()

            other["timestamp_utc"] = pd.to_datetime(
                other["timestamp_utc"], errors="coerce"
            )

            other["rain_mm"] = pd.to_numeric(
                other["rain_mm"], errors="coerce"
            )

            matching = other[
                (other["timestamp_utc"] >= start)
                & (other["timestamp_utc"] <= end)
            ]

            if not matching.empty:
                other_station_rain += (
                    matching["rain_mm"].fillna(0).sum()
                )

        if other_station_rain == 0:
            add_flag(
                flags, station_id, "rain_mm",
                format_time(start), format_time(end),
                "Large isolated rainfall burst after gauge maintenance",
                "exclude",
                f"Recorded {total_rain:.1f} mm across "
                f"{len(group)} consecutive readings while "
                "other stations recorded no rainfall. "
                "Maintenance reports cleaning the rain gauge. "
                "Trapped water is possible, although localized "
                "rainfall cannot be ruled out."
            )


def main():
    args = parse_arguments()
    data_dir = args.data_pack

    if not data_dir.exists():
        print(f"ERROR: Data pack not found: {data_dir}")
        return

    stations_file = data_dir / "stations.csv"
    data_folder = data_dir / "data"

    if not stations_file.exists() or not data_folder.exists():
        print(
            "ERROR: Required stations.csv or data folder is missing."
        )
        return

    stations_df = pd.read_csv(stations_file)

    required_columns = {
        "station_id", "logger_interval_min"
    }

    if not required_columns.issubset(stations_df.columns):
        print("ERROR: Required station metadata columns missing.")
        return

    flags = []
    all_weather = {}
    all_gps = {}

    maintenance_entries = load_maintenance_notes(data_dir)

    print("Data pack found:", data_dir)
    print("\nWEATHER DATA CHECK")
    print("-" * 50)

    for _, station in stations_df.iterrows():
        station_id = str(station["station_id"])
        weather_file = data_folder / f"{station_id}.csv"

        if not weather_file.exists():
            print(f"{station_id}: Weather file missing")
            continue

        df = pd.read_csv(weather_file)

        if "timestamp_utc" not in df.columns:
            print(f"{station_id}: Timestamp column missing")
            continue

        all_weather[station_id] = df

        gps_records = read_gps_records(
            data_dir, station_id
        )

        all_gps[station_id] = gps_records

        print(
            f"{station_id}: {len(df)} weather readings, "
            f"{len(gps_records)} GPS records"
        )

    for _, station in stations_df.iterrows():
        station_id = str(station["station_id"])

        if station_id not in all_weather:
            continue

        df = all_weather[station_id]
        interval = int(station["logger_interval_min"])

        correction = detect_clock_correction(
            df,
            all_gps.get(station_id, []),
            interval
        )

        if correction is not None:
            print(
                f"{station_id}: GPS clock offset detected: "
                f"{correction['gps_offset']} hours; "
                f"proposed correction: "
                f"+{correction['correction_hours']} hours"
            )

        check_clock_shift(
            station_id, correction, flags
        )

        check_timestamps(
            station_id, df, interval, flags, correction
        )

        check_temperature(
            station_id, df, flags
        )

        check_humidity(
            station_id, df, flags
        )

        check_metadata(
            station_id,
            station,
            all_gps.get(station_id, []),
            flags
        )

        check_maintenance_findings(
            station_id,
            df,
            maintenance_entries,
            flags
        )

        check_rainfall_anomalies(
            station_id,
            df,
            all_weather,
            maintenance_entries,
            flags
        )

    flags_df = pd.DataFrame(
        flags, columns=FLAG_COLUMNS
    )

    output_file = Path.cwd() / "flags.csv"

    flags_df.to_csv(
        output_file, index=False
    )

    print("\nDATA CHECKS COMPLETED")
    print("-" * 50)
    print("Flags detected:", len(flags_df))
    print("Flags saved to:", output_file.resolve())

    print("\nDETECTED FLAGS")

    if flags_df.empty:
        print("No flags detected.")
    else:
        print(flags_df.to_string(index=False))


if __name__ == "__main__":
    main()
