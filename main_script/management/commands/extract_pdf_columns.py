from django.core.management.base import BaseCommand
import requests
import pdfplumber
import os
from datetime import datetime, timedelta
from main_script.models import MaharashtraData
import calendar
import re


class Command(BaseCommand):
    help = "Universal PDF extractor (FINAL STABLE VERSION)"

    def add_arguments(self, parser):
        parser.add_argument('--year', type=int, required=True)
        parser.add_argument('--month', type=int, required=False, help='Specific month to run (1-12)')

    # 🔥 Normalize header text
    def normalize(self, text):
        return text.replace("\n", "").replace(" ", "").replace(".", "").upper()

    # Build a strict tokenized variant for resilient header matching
    def compact(self, text):
        return re.sub(r"[^A-Z0-9]", "", str(text).upper())

    # 🔥 Safe float conversion
    def safe_float(self, val):
        try:
            return float(str(val).replace(",", "").strip())
        except:
            return 0.0

    # 🔥 FINAL FIXED COLUMN DETECTION
    def detect_columns(self, headers):
        wind_index = None
        solar_index = None
        state_index = None

        clean_headers = []

        compact_headers = []

        # Normalize headers
        for h in headers:
            if h:
                clean_headers.append(self.normalize(h))
                compact_headers.append(self.compact(h))
            else:
                clean_headers.append("")
                compact_headers.append("")

        # ✅ WIND (supports legacy + renamed headers)
        for i, col in enumerate(clean_headers):
            if not col:
                continue

            compact_col = compact_headers[i]

            # Old format: ...WIND...
            if "WIND" in col:
                wind_index = i
                break

            # Newer format observed in some PDFs: RGWPINPDL / RGW...
            if re.search(r"(^|[^A-Z])RGW[A-Z0-9]*", col) or col.startswith("RGW"):
                wind_index = i
                break

            # Another occasional variant: WIND may be split/merged in OCR output
            if "WIND" in compact_col:
                wind_index = i
                break

        # ✅ SOLAR (added in newer formats like 2014)
        for i, col in enumerate(clean_headers):
            if not col:
                continue

            compact_col = compact_headers[i]
            if "SOLAR" in col or "SOLAR" in compact_col:
                solar_index = i
                break

        # 🔥 STATE DEMAND (IMPORTANT: PICK FROM RIGHT)
        for i in range(len(clean_headers) - 1, -1, -1):
            col = clean_headers[i]
            compact_col = compact_headers[i]

            if not col:
                continue

            # Strong match: STATE DEMAND WITH LS (legacy) and WITH LS+LM (new)
            if (
                "STATE" in compact_col
                and "DEM" in compact_col
                and "LS" in compact_col
            ):
                state_index = i
                break

        # 🔥 Fallback (if above fails)
        if state_index is None:
            for i in range(len(clean_headers) - 1, -1, -1):
                compact_col = compact_headers[i]

                # Prefer a state-demand style token even if OCR dropped symbols
                if "STATE" in compact_col and "DEM" in compact_col:
                    state_index = i
                    break

                # Last-resort fallback
                if "STATE" in compact_col:
                    state_index = i
                    break

        return wind_index, solar_index, state_index, clean_headers

    # Find the hourly-load table even when page positions change across years
    def find_hourly_table(self, pdf):
        best = None
        best_score = -1
        any_table_found = False

        for page in pdf.pages:
            tables = page.extract_tables() or []
            if not tables:
                continue

            any_table_found = True

            for table in tables:
                if not table or not table[0]:
                    continue

                headers = table[0]
                wind_index, solar_index, state_index, clean_headers = self.detect_columns(headers)

                compact_headers = [self.compact(h) if h else "" for h in headers]
                has_time_header = any(
                    "TIME" in h or "TIMESRNO" in h for h in compact_headers
                )

                # Strongly favor the real hourly table (TIME + WIND + STATE)
                score = 0
                if wind_index is not None:
                    score += 3
                if state_index is not None:
                    score += 3
                if solar_index is not None:
                    score += 1
                if has_time_header:
                    score += 3
                if len(table) >= 20:
                    score += 1

                if score > best_score:
                    best_score = score
                    best = {
                        "table": table,
                        "wind_index": wind_index,
                        "solar_index": solar_index,
                        "state_index": state_index,
                        "clean_headers": clean_headers,
                    }

        if not any_table_found:
            return None

        # Require both core columns to avoid outage/tripping tables
        if best and best["wind_index"] is not None and best["state_index"] is not None:
            return best

        return None

    def handle(self, *args, **kwargs):
        year = kwargs['year']
        month = kwargs.get('month')

        if month:
            start_date = datetime(year, month, 1)
            last_day = calendar.monthrange(year, month)[1]
            end_date = datetime(year, month, last_day)
        else:
            start_date = datetime(year, 1, 1)
            end_date = datetime(year, 12, 31)

        current_date = start_date

        total_inserted = 0
        total_updated = 0

        monthly_inserted = 0
        monthly_updated = 0
        monthly_blocks = 0
        missing_dates = []

        current_month = start_date.month

        while current_date <= end_date:

            date_str = current_date.strftime("%d%m%Y")
            date_str2 = current_date.strftime("%d%b%Y") # e.g. 28Apr2026
            
            url1 = f"https://mahasldc.in/assets/shared/reports/dr0_{date_str}.pdf"
            url2 = f"https://mahasldc.in/assets/shared/reports/WEBSITE{date_str2}.pdf"
            
            pdf_path = f"temp_{date_str}.pdf"

            self.stdout.write(f"\n📅 Processing: {date_str}")

            day_inserted = 0
            day_updated = 0
            day_blocks = 0

            try:
                # Try format 1
                response = requests.get(url1, timeout=10)
                
                # If format 1 fails, try format 2
                if response.status_code != 200:
                    response = requests.get(url2, timeout=10)

                if response.status_code != 200:
                    self.stdout.write("❌ No PDF")
                    missing_dates.append(date_str)
                    continue

                with open(pdf_path, "wb") as f:
                    f.write(response.content)

                with pdfplumber.open(pdf_path) as pdf:
                    selected = self.find_hourly_table(pdf)

                    if not selected:
                        self.stdout.write("⚠️ No table found")
                        missing_dates.append(date_str)
                        continue

                    table = selected["table"]
                    wind_index = selected["wind_index"]
                    solar_index = selected["solar_index"]
                    state_index = selected["state_index"]
                    clean_headers = selected["clean_headers"]

                    # ❌ Still not found
                    if wind_index is None or state_index is None:
                        self.stdout.write("❌ Columns not found")
                        self.stdout.write(f"HEADERS DEBUG: {clean_headers}")
                        missing_dates.append(date_str)
                        continue

                    # 🔥 Extract rows
                    for row in table[1:]:
                        if not row:
                            continue

                        first_col = str(row[0]).strip() if row[0] else ""

                        if any(x in first_col.upper() for x in ["MU", "TOTAL", "AVG"]):
                            continue

                        if not first_col.isdigit():
                            continue

                        try:
                            time_block = int(first_col)

                            wind_value = self.safe_float(row[wind_index])
                            solar_value = (
                                self.safe_float(row[solar_index])
                                if solar_index is not None and solar_index < len(row)
                                else None
                            )
                            state_value = self.safe_float(row[state_index])

                            obj, created = MaharashtraData.objects.update_or_create(
                                date=current_date.date(),
                                time_block=time_block,
                                defaults={
                                    'wind': wind_value,
                                    'solar': solar_value,
                                    'state_demand': state_value
                                }
                            )

                            day_blocks += 1

                            if created:
                                day_inserted += 1
                                total_inserted += 1
                                monthly_inserted += 1
                            else:
                                day_updated += 1
                                total_updated += 1
                                monthly_updated += 1

                        except:
                            continue

                    # 🔥 Validate full day
                    if day_blocks != 24:
                        missing_dates.append(date_str)

                    monthly_blocks += day_blocks

                    self.stdout.write(
                        f"✅ {date_str} → Inserted: {day_inserted}, "
                        f"Updated: {day_updated}, Blocks: {day_blocks}/24 "
                        f"{'✅' if day_blocks == 24 else '❌'}"
                    )

            except Exception as e:
                self.stdout.write(f"⚠️ Error: {str(e)}")

            finally:
                if os.path.exists(pdf_path):
                    os.remove(pdf_path)

                next_day = current_date + timedelta(days=1)

                # 📊 Monthly summary
                if next_day.month != current_month:
                    expected_blocks = calendar.monthrange(year, current_month)[1] * 24
                    missing_blocks = expected_blocks - monthly_blocks

                    self.stdout.write(
                        f"\n📊 {calendar.month_name[current_month]} {year} Summary:"
                    )
                    self.stdout.write(
                        f"Inserted: {monthly_inserted}, Updated: {monthly_updated}"
                    )
                    self.stdout.write(
                        f"Blocks: {monthly_blocks}/{expected_blocks} "
                        f"Missing: {missing_blocks} "
                        f"{'✅' if missing_blocks == 0 else '❌'}"
                    )

                    if missing_dates:
                        self.stdout.write(f"Missing Dates: {missing_dates}")

                    # Reset
                    monthly_inserted = 0
                    monthly_updated = 0
                    monthly_blocks = 0
                    missing_dates = []
                    current_month = next_day.month

                current_date = next_day

        self.stdout.write(
            self.style.SUCCESS(
                f"\n🎉 FINAL → Inserted: {total_inserted}, Updated: {total_updated}"
            )
        )