import json
import re
from io import BytesIO
from urllib.parse import urljoin, urlparse

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup


st.set_page_config(page_title="Homes.com table", layout="wide")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,pt-BR;q=0.8,pt;q=0.7",
}

PRICE_RE = re.compile(r"\$[\s]*([\d]{1,3}(?:,[\d]{3})*(?:\.\d+)?)")
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-3]\d)\b")
LATLNG_RE = re.compile(r'"latitude"\s*:\s*([-\d.]+)\s*,\s*"longitude"\s*:\s*([-\d.]+)')
GEO_RE = re.compile(r'"geo"\s*:\s*\{.*?"latitude"\s*:\s*([-\d.]+).*?"longitude"\s*:\s*([-\d.]+)', re.S)


def clean(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


@st.cache_data(ttl=3600, show_spinner=False)
def fetch(url: str):
    r = requests.get(url, headers=HEADERS, timeout=35)
    return r.status_code, r.url, r.text


def soup_from(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def page_text(html: str) -> str:
    soup = soup_from(html)
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return clean(soup.get_text(" ", strip=True))


def get_lines(text: str):
    return [clean(x) for x in re.split(r"[\r\n]+", text) if clean(x)]


def extract_property_key(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    return path.split("/")[-1] if path else ""


def find_first(patterns, text, flags=re.I | re.S):
    for pat in patterns:
        m = re.search(pat, text, flags)
        if m:
            return m
    return None


def text_between(text: str, start: str, ends: list[str]) -> str:
    idx = text.lower().find(start.lower())
    if idx == -1:
        return ""
    sub = text[idx + len(start):]
    end_idx = len(sub)
    for end in ends:
        p = sub.lower().find(end.lower())
        if p != -1:
            end_idx = min(end_idx, p)
    return clean(sub[:end_idx])


def parse_jsonld(html: str):
    soup = soup_from(html)
    items = []
    for sc in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = sc.get_text(strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and "@graph" in data and isinstance(data["@graph"], list):
                for g in data["@graph"]:
                    if isinstance(g, dict):
                        items.append(g)
            elif isinstance(data, dict):
                items.append(data)
        except Exception:
            pass
    return items


def parse_top_fields(html: str, final_url: str) -> dict:
    soup = soup_from(html)
    text = page_text(html)
    lines = get_lines(text)
    graph = parse_jsonld(html)

    # Basic title/address guesses
    title = clean(soup.title.get_text(" ", strip=True)) if soup.title else ""
    address_line_1 = ""
    address_line_2 = ""
    address_line_3 = ""

    # Find street-like line in visible text
    street_re = re.compile(r"^\d{1,6}\s+.+?(?:Ave|Avenue|St|Street|Rd|Road|Dr|Drive|Ln|Lane|Blvd|Boulevard|Ct|Court|Cir|Circle|Ter|Terrace|Way|Pl|Place|Pkwy|Parkway|Hwy|Highway)\b.*$", re.I)
    idx_street = None
    for i, line in enumerate(lines[:120]):
        if street_re.match(line):
            address_line_1 = line
            idx_street = i
            break

    if idx_street is not None:
        if idx_street + 1 < len(lines):
            address_line_2 = lines[idx_street + 1]
        if idx_street + 2 < len(lines):
            address_line_3 = lines[idx_street + 2]

    # Neighborhood line
    for line in lines[:160]:
        if "Neighborhood" in line:
            address_line_3 = line
            break

    # Price
    price = ""
    m = find_first([
        r"(\$[\s]*[\d]{1,3}(?:,[\d]{3})*(?:\.\d+)?)\s*Per Month",
        r"\$[\s]*([\d]{1,3}(?:,[\d]{3})*(?:\.\d+)?)",
    ], text)
    if m:
        price = m.group(1).replace(" ", "")

    # Beds / Baths / Sq Ft / Built
    beds = ""
    baths = ""
    sq_ft = ""
    built_year = ""

    m = find_first([r"(\d+(?:\.\d+)?)\s*Beds?\b"], text)
    if m:
        beds = m.group(1)

    m = find_first([r"(\d+(?:\.\d+)?)\s*Baths?\b"], text)
    if m:
        baths = m.group(1)

    m = find_first([r"([\d,]+)\s*Sq\s*Ft\b", r"([\d,]+)\s*SqFt\b"], text)
    if m:
        sq_ft = m.group(1)

    m = find_first([r"\b(19[5-9]\d|20[0-3]\d)\s*Built\b", r"\bBuilt\s*(19[5-9]\d|20[0-3]\d)\b"], text)
    if m:
        built_year = m.group(1)

    # JSON-LD fallback
    for item in graph:
        if not price:
            try:
                offer = item.get("offers", {})
                if isinstance(offer, dict) and offer.get("price"):
                    price = str(offer["price"])
            except Exception:
                pass

        if not beds:
            nb = item.get("numberOfBedrooms")
            if nb is not None:
                beds = str(nb)

        if not baths:
            nb = item.get("numberOfBathroomsTotal")
            if nb is not None:
                baths = str(nb)

        if not sq_ft:
            fs = item.get("floorSize", {})
            if isinstance(fs, dict) and fs.get("value"):
                sq_ft = str(fs["value"])

        if not built_year and item.get("yearBuilt"):
            built_year = str(item["yearBuilt"])

        if not address_line_1:
            addr = item.get("address", {})
            if isinstance(addr, dict):
                street = clean(str(addr.get("streetAddress", "")))
                city = clean(str(addr.get("addressLocality", "")))
                region = clean(str(addr.get("addressRegion", "")))
                postal = clean(str(addr.get("postalCode", "")))
                address_line_1 = street
                address_line_2 = ", ".join([x for x in [city, region, postal] if x])

        if not address_line_3:
            geo = item.get("geo", {})
            if isinstance(geo, dict):
                lat = clean(str(geo.get("latitude", "")))
                lng = clean(str(geo.get("longitude", "")))
                if lat and lng:
                    address_line_3 = f"{lat}, {lng}"

    # Coordinates from raw HTML
    lat = ""
    lng = ""
    m = GEO_RE.search(html) or LATLNG_RE.search(html)
    if m:
        lat = m.group(1)
        lng = m.group(2)

    # Description / About This Home
    about = text_between(
        text,
        "About This Home",
        [
            "Condo Details",
            "Schools",
            "Transit",
            "Area Factors",
            "Environmental Factors",
            "Property History",
            "Nearby Homes",
            "Map",
        ],
    )

    return {
        "property_key": extract_property_key(final_url),
        "title": title,
        "price": price,
        "address_line_1": address_line_1,
        "address_line_2": address_line_2,
        "address_line_3": address_line_3,
        "beds": beds,
        "baths": baths,
        "sq_ft": sq_ft,
        "built_year": built_year,
        "latitude": lat,
        "longitude": lng,
        "about": about,
        "raw_text": text,
    }


def find_neighborhood_url(html: str, page_url: str) -> str:
    soup = soup_from(html)
    for a in soup.select("a[href]"):
        txt = clean(a.get_text(" ", strip=True))
        href = a.get("href", "")
        if "Neighborhood" in txt and href:
            return urljoin(page_url, href)
    return ""


def parse_neighborhood_page(html: str) -> dict:
    text = page_text(html)

    def grab(label, suffix=None):
        if suffix:
            pat = rf"{re.escape(label)}\s+([^\n\r]+?\s+{re.escape(suffix)})"
        else:
            pat = rf"{re.escape(label)}\s+([^\n\r]+)"
        m = re.search(pat, text, re.I)
        return clean(m.group(1)) if m else ""

    return {
        "neighborhood_median_lot_size": grab("Median Lot Size"),
        "neighborhood_renters_pct": grab("% Renters"),
        "neighborhood_avg_household_income": grab("Avg. Household Income"),
        "neighborhood_college_grads_pct": grab("% of College Grads"),
        "neighborhood_median_age": grab("Median Age"),
        "neighborhood_avg_house_size": grab("Avg. House Size"),
        "neighborhood_commercial_pct": grab("% Commercial") or grab("% Commercial Property"),
        "neighborhood_description": text_between(
            text,
            "Explore this Neighborhood",
            ["Parks in this Area", "Map", "Crime Score", "Bike Score", "Walk Score", "Transit Score", "Sound Score"]
        ),
    }


def parse_school_cards(text: str):
    chunk = text_between(text, "Schools", ["See All Schools", "Transit", "Parks in this Area", "Area Factors", "Environmental Factors", "Map"])
    if not chunk:
        return []

    # Example:
    # Silver Bluff Elementary School PK to 5th Public 3 min walk C+ 6
    patt = re.compile(
        r"(?P<name>.+?)\s+"
        r"(?P<level>PK to 5th|6th to 8th|9th to 12th|K to 8th|PK to 8th|K to 12th)\s+Public\s+"
        r"(?P<distance>\d+\s+min\s+(?:walk|drive))"
        r"(?:\s+(?P<grade>[A-F][+-]?\s*\d+))?",
        re.I,
    )

    schools = []
    for m in patt.finditer(chunk):
        schools.append({
            "name": clean(m.group("name")),
            "level": clean(m.group("level")),
            "distance": clean(m.group("distance")),
            "grade": clean(m.group("grade") or ""),
        })
    return schools[:3]


def parse_parks(text: str):
    chunk = text_between(text, "Parks in this Area", ["Map", "Crime Score", "Bike Score", "Walk Score", "Transit Score", "Sound Score", "Nearby Homes"])
    if not chunk:
        return []

    # Example:
    # Marjorie Stoneman Douglas Mini Park 10 min walk Picnic Area Playground Parking Lot
    patt = re.compile(
        r"(?P<name>.+?)\s+(?P<walk>\d+\s+min\s+walk)\s+(?P<features>.+?)(?=(?:\s+[A-Z][^0-9]{2,30}\s+\d+\s+min\s+walk)|$)",
        re.I,
    )

    parks = []
    for m in patt.finditer(chunk):
        parks.append({
            "name": clean(m.group("name")),
            "walk_time": clean(m.group("walk")),
            "amenities": clean(m.group("features")),
        })

    return parks[:3]


def parse_transit(text: str):
    chunk = text_between(text, "Transit", ["Airport", "Area Factors", "Environmental Factors", "Map", "Nearby Homes"])
    if not chunk:
        return []

    # Example:
    # Subway Brickell (Metromover) 7 min drive
    # Commuter Rail Coconut Grove 7 min walk
    patt = re.compile(
        r"(?P<type>Subway|Commuter Rail|Bus|Airport)\s+"
        r"(?P<name>.+?)\s+"
        r"(?P<distance>\d+\s+min\s+(?:walk|drive))",
        re.I,
    )

    items = []
    for m in patt.finditer(chunk):
        items.append({
            "type": clean(m.group("type")),
            "name": clean(m.group("name")),
            "distance": clean(m.group("distance")),
        })
    return items[:3]


def parse_scores(text: str):
    # Keep both structured score fields and readable raw text.
    area = text_between(text, "Area Factors", ["Environmental Factors", "Property History", "Map", "Nearby Homes"])
    env = text_between(text, "Environmental Factors", ["Property History", "Map", "Nearby Homes"])

    # Best effort score extraction.
    crime = ""
    walk = ""
    transit = ""
    bike = ""
    sound = ""

    m = re.search(r"Low Crime\s+(\d+\s*/\s*10)", area, re.I)
    if m:
        crime = clean(m.group(1))

    m = re.search(r"Walk\s+Score\s*(\d+\s*/\s*100)", text, re.I)
    if m:
        walk = clean(m.group(1))
    else:
        m = re.search(r"\bWalk\b.*?(\d+\s*/\s*100)", area, re.I)
        if m:
            walk = clean(m.group(1))

    m = re.search(r"\bTransit\b.*?(\d+\s*/\s*100)", area, re.I)
    if m:
        transit = clean(m.group(1))

    m = re.search(r"\bBike\b.*?(\d+\s*/\s*100)", area, re.I)
    if m:
        bike = clean(m.group(1))

    m = re.search(r"\bSound\b.*?(\d+\s*/\s*100)", env, re.I)
    if m:
        sound = clean(m.group(1))
    else:
        m = re.search(r"Busy\s+(\d+\s*/\s*100)", env, re.I)
        if m:
            sound = clean(m.group(1))

    return {
        "area_factors_text": area,
        "environmental_factors_text": env,
        "crime_score": crime,
        "walk_score": walk,
        "bike_score": bike,
        "transit_score": transit,
        "sound_score": sound,
    }


def parse_mls_raw_sections(text: str):
    # Best effort: pull the sections if they are present in the page text.
    section_names = [
        "Rental Info",
        "Listing Details",
        "Interior Features",
        "Exterior Features",
        "Garage/Parking",
        "Utilities",
        "Condo/Co-op/Association",
        "Lot Info",
    ]
    out = {}
    for i, sec in enumerate(section_names):
        idx = text.lower().find(sec.lower())
        if idx == -1:
            continue
        end = len(text)
        for next_sec in section_names[i + 1:]:
            p = text.lower().find(next_sec.lower(), idx + 1)
            if p != -1:
                end = min(end, p)
        out[sec] = clean(text[idx:end])

    return out


def parse_kv_pairs(raw_text: str):
    # Generic label:value harvesting from a raw section.
    # This is intentionally permissive.
    pairs = {}
    patt = re.compile(r"([A-Za-z][A-Za-z0-9 /&().,_-]{1,80}?)\s*:\s*([^:]{1,250}?)(?=\s+[A-Z][A-Za-z0-9 /&().,_-]{1,80}?\s*:|$)")
    for m in patt.finditer(raw_text):
        k = clean(m.group(1))
        v = clean(m.group(2))
        if k and v:
            pairs[k] = v
    return pairs


def extract_row(url: str) -> dict:
    base = {
        "url": url,
        "status": "",
        "property_key": extract_property_key(url),
        "price": "",
        "address_line_1": "",
        "address_line_2": "",
        "address_line_3": "",
        "beds": "",
        "baths": "",
        "sq_ft": "",
        "built_year": "",
        "latitude": "",
        "longitude": "",
        "about": "",
        "neighborhood_median_lot_size": "",
        "neighborhood_renters_pct": "",
        "neighborhood_avg_household_income": "",
        "neighborhood_college_grads_pct": "",
        "neighborhood_median_age": "",
        "neighborhood_avg_house_size": "",
        "neighborhood_commercial_pct": "",
        "crime_score": "",
        "bike_score": "",
        "walk_score": "",
        "transit_score": "",
        "sound_score": "",
        "area_factors_text": "",
        "environmental_factors_text": "",
        "school_1_name": "",
        "school_1_level": "",
        "school_1_grade": "",
        "school_1_distance": "",
        "school_2_name": "",
        "school_2_level": "",
        "school_2_grade": "",
        "school_2_distance": "",
        "school_3_name": "",
        "school_3_level": "",
        "school_3_grade": "",
        "school_3_distance": "",
        "park_1_name": "",
        "park_1_walk_time": "",
        "park_1_amenities": "",
        "park_2_name": "",
        "park_2_walk_time": "",
        "park_2_amenities": "",
        "park_3_name": "",
        "park_3_walk_time": "",
        "park_3_amenities": "",
        "transit_1_type": "",
        "transit_1_name": "",
        "transit_1_distance": "",
        "transit_2_type": "",
        "transit_2_name": "",
        "transit_2_distance": "",
        "transit_3_type": "",
        "transit_3_name": "",
        "transit_3_distance": "",
        "mls_raw_json": "",
    }

    try:
        status, final_url, html = fetch(url)
        base["status"] = f"http_{status}"
        if status >= 400:
            return base

        text = page_text(html)

        top = parse_top_fields(html, final_url)
        base.update({
            "property_key": top["property_key"],
            "price": top["price"],
            "address_line_1": top["address_line_1"],
            "address_line_2": top["address_line_2"],
            "address_line_3": top["address_line_3"],
            "beds": top["beds"],
            "baths": top["baths"],
            "sq_ft": top["sq_ft"],
            "built_year": top["built_year"],
            "latitude": top["latitude"],
            "longitude": top["longitude"],
            "about": top["about"],
        })

        # Neighborhood page
        nb_url = find_neighborhood_url(html, final_url)
        if nb_url:
            try:
                nb_status, nb_final, nb_html = fetch(nb_url)
                if nb_status < 400:
                    nb = parse_neighborhood_page(nb_html)
                    base.update(nb)
            except Exception:
                pass

        # Schools / parks / transit
        schools = parse_school_cards(text)
        parks = parse_parks(text)
        transit = parse_transit(text)

        for i in range(min(3, len(schools))):
            base[f"school_{i+1}_name"] = schools[i].get("name", "")
            base[f"school_{i+1}_level"] = schools[i].get("level", "")
            base[f"school_{i+1}_grade"] = schools[i].get("grade", "")
            base[f"school_{i+1}_distance"] = schools[i].get("distance", "")

        for i in range(min(3, len(parks))):
            base[f"park_{i+1}_name"] = parks[i].get("name", "")
            base[f"park_{i+1}_walk_time"] = parks[i].get("walk_time", "")
            base[f"park_{i+1}_amenities"] = parks[i].get("amenities", "")

        for i in range(min(3, len(transit))):
            base[f"transit_{i+1}_type"] = transit[i].get("type", "")
            base[f"transit_{i+1}_name"] = transit[i].get("name", "")
            base[f"transit_{i+1}_distance"] = transit[i].get("distance", "")

        # Scores
        scores = parse_scores(text)
        base.update(scores)

        # Best effort MLS sections
        raw_sections = parse_mls_raw_sections(text)
        kv = {}
        for sec_name, sec_text in raw_sections.items():
            kv[sec_name] = parse_kv_pairs(sec_text)
        base["mls_raw_json"] = json.dumps(kv, ensure_ascii=False)

        base["status"] = "ok"
        return base

    except Exception as e:
        base["status"] = f"error: {type(e).__name__}"
        return base


st.title("Homes.com → tabela")
st.caption("Cole uma URL por linha. O app tenta extrair os campos principais, neighborhood, escolas, parques, transit e fatores.")

default_urls = """https://www.homes.com/property/2635-sw-24th-ave-miami-fl-unit-si-id1056546p/vnzwh9yzxqd5y/"""
urls_text = st.text_area("URLs", value=default_urls, height=180)

col1, col2 = st.columns(2)
with col1:
    run = st.button("Gerar tabela", type="primary")
with col2:
    st.write("")

if run:
    urls = [u.strip() for u in urls_text.splitlines() if u.strip()]
    if not urls:
        st.warning("Cole pelo menos uma URL.")
        st.stop()

    rows = []
    progress = st.progress(0)
    status = st.empty()

    for i, url in enumerate(urls, start=1):
        status.write(f"Processando {i}/{len(urls)}")
        rows.append(extract_row(url))
        progress.progress(i / len(urls))

    df = pd.DataFrame(rows)

    preferred = [
        "status", "url", "price",
        "address_line_1", "address_line_2", "address_line_3",
        "beds", "baths", "sq_ft", "built_year",
        "latitude", "longitude",
        "neighborhood_median_lot_size", "neighborhood_renters_pct",
        "neighborhood_avg_household_income", "neighborhood_college_grads_pct",
        "neighborhood_median_age", "neighborhood_avg_house_size",
        "neighborhood_commercial_pct",
        "school_1_name", "school_1_level", "school_1_grade", "school_1_distance",
        "school_2_name", "school_2_level", "school_2_grade", "school_2_distance",
        "school_3_name", "school_3_level", "school_3_grade", "school_3_distance",
        "park_1_name", "park_1_walk_time", "park_1_amenities",
        "park_2_name", "park_2_walk_time", "park_2_amenities",
        "park_3_name", "park_3_walk_time", "park_3_amenities",
        "transit_1_type", "transit_1_name", "transit_1_distance",
        "transit_2_type", "transit_2_name", "transit_2_distance",
        "transit_3_type", "transit_3_name", "transit_3_distance",
        "crime_score", "bike_score", "walk_score", "transit_score", "sound_score",
        "area_factors_text", "environmental_factors_text",
        "about", "mls_raw_json",
    ]
    cols = [c for c in preferred if c in df.columns] + [c for c in df.columns if c not in preferred]
    df = df[cols]

    st.success(f"Pronto: {len(df)} imóveis processados.")
    st.dataframe(df, use_container_width=True, hide_index=True)

    csv_bytes = df.to_csv(index=False).encode("utf-8-sig")
    st.download_button("Baixar CSV", data=csv_bytes, file_name="homes_table.csv", mime="text/csv")

    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="homes")
    st.download_button(
        "Baixar Excel",
        data=output.getvalue(),
        file_name="homes_table.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    with st.expander("Ver o JSON bruto da primeira linha"):
        if len(rows) > 0:
            st.code(json.dumps(rows[0], ensure_ascii=False, indent=2), language="json")
