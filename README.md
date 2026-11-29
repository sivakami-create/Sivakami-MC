Full Name: SIVAKAMI M C
Email: sivakamimc@gmail.com
Video: https://drive.google.com/file/d/10mhQnedhZFA2rpXuIh5fF2EfqN4jXnfO/view?usp=sharing
Run: `python checker.py "<path-to-data-pack>"`

# Aeron Weather Station Data Quality Checker

## Project Overview

This project analyses weather and GPS data from eight stations to identify data quality issues and help determine which station requires technician attention.

## How to Run

1. Install Python and the required dependency:

   `pip install pandas`

2. Run the checker from the project directory:

   `python checker.py "<path-to-data-pack>"`

3. The program generates `flags.csv` in the current working directory.

Replace `<path-to-data-pack>` with the location of the supplied data folder.

## Checks Performed

- **Timestamp checks:** Detect duplicate timestamps, missing intervals and clock inconsistencies.
- **GPS checks:** Compare GPS timestamps and positions with station records.
- **Temperature checks:** Identify suspicious temperature readings.
- **Humidity checks:** Identify readings outside valid percentage limits.
- **Metadata checks:** Compare station coordinates with GPS positions.
- **Maintenance checks:** Use maintenance notes to identify possible sensor-related issues.
- **Rainfall checks:** Identify unusual rainfall events for review.

## Output

The checker generates `flags.csv` with the following columns:

- station_id
- channel
- start_utc
- end_utc
- issue
- action
- note

Actions indicate whether the data should be excluded, corrected or kept.

## Limitations and Further Work

- Some unusual readings require independent weather observations or technician verification.
- The S04 rainfall event needs independent confirmation.
- The S02 pressure sensor replacement requires calibration verification.
- The S05 station coordinates should be checked against an official site record.
- The checker has been evaluated on the supplied data pack; further testing on unseen data packs is required.

The original data pack is not included in this repository.