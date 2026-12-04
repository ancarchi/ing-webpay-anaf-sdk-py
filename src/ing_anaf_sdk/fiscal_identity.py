"""Romanian fiscal identity normalization. Structural checks are not registry proof."""
from datetime import date
import re
import unicodedata

INDIVIDUAL_PLACEHOLDER_ID = "0000000000000"
_CUI_WEIGHTS = (7,5,3,2,1,7,5,3,2)
_CNP_WEIGHTS = (2,7,9,1,4,6,3,5,8,2,7,9)
_COUNTIES = dict(pair.split(":") for pair in (
    "ALBA:AB|ARAD:AR|ARGES:AG|BACAU:BC|BIHOR:BH|BISTRITA-NASAUD:BN|"
    "BOTOSANI:BT|BRASOV:BV|BRAILA:BR|BUCURESTI:B|BUZAU:BZ|CARAS-SEVERIN:CS|"
    "CALARASI:CL|CLUJ:CJ|CONSTANTA:CT|COVASNA:CV|DAMBOVITA:DB|DOLJ:DJ|"
    "GALATI:GL|GIURGIU:GR|GORJ:GJ|HARGHITA:HR|HUNEDOARA:HD|IALOMITA:IL|"
    "IASI:IS|ILFOV:IF|MARAMURES:MM|MEHEDINTI:MH|MURES:MS|NEAMT:NT|OLT:OT|"
    "PRAHOVA:PH|SATU MARE:SM|SALAJ:SJ|SIBIU:SB|SUCEAVA:SV|TELEORMAN:TR|"
    "TIMIS:TM|TULCEA:TL|VASLUI:VS|VALCEA:VL|VRANCEA:VN"
).split("|"))
_CODES = frozenset(_COUNTIES.values())


def _normalize_text(text: str) -> str:
    text = re.sub(r"[\u0300-\u036f]", "", unicodedata.normalize("NFD", text)).upper()
    text = re.sub(r"\b(MUNICIPIUL|MUN\.?|JUDETUL|JUD\.?)\b", " ", text, flags=re.ASCII)
    return " ".join(text.split())


def has_valid_cui_checksum(cui: str) -> bool:
    if type(cui) is not str or not re.fullmatch(r"[0-9]{2,10}",cui):
        return False
    rest = sum(int(x)*w for x,w in zip(cui[:-1].zfill(9),_CUI_WEIGHTS))*10 % 11
    return (0 if rest==10 else rest)==int(cui[-1])


def normalize_cui(raw: str) -> str | None:
    if type(raw) is not str or len(raw)>256:
        return None
    value = re.sub(r"\s+","",raw).upper().removeprefix("RO")
    return value if has_valid_cui_checksum(value) else None


def iso_county_code(raw: str) -> str | None:
    if type(raw) is not str or len(raw)>256:
        return None
    text = _normalize_text(raw)
    short = text.removeprefix("RO-")
    code = short if short in _CODES else _COUNTIES.get(text)
    return "RO-"+code if code else None


def cius_city_name(raw: str, county_iso: str) -> str | None:
    if type(raw) is not str or len(raw)>256 or type(county_iso) is not str or county_iso not in {"RO-"+code for code in _CODES}:
        return None
    value = raw.strip()
    if not value:
        return None
    if county_iso!="RO-B":
        return value
    match=re.search(r"SECTOR\s*([1-6])\b",_normalize_text(value),flags=re.ASCII)
    return "SECTOR"+match[1] if match else None


def normalize_cnp(raw: str) -> str | None:
    if type(raw) is not str or len(raw)>256:
        return None
    value=re.sub(r"\s+","",raw)
    if not re.fullmatch(r"[1-9][0-9]{12}",value):
        return None
    first=int(value[0])
    centuries=(1900,) if first in (1,2) else (1800,) if first in (3,4) else (2000,) if first in (5,6) else (1900,2000)
    for century in centuries:
        try:
            date(century+int(value[1:3]),int(value[3:5]),int(value[5:7]))
            break
        except ValueError:
            continue
    else:
        return None
    rest=sum(int(x)*w for x,w in zip(value[:12],_CNP_WEIGHTS))%11
    return value if (1 if rest==10 else rest)==int(value[-1]) else None


def normalize_national_id_card(serie: str, number: str) -> str | None:
    if type(serie) is not str or type(number) is not str or len(serie)>64 or len(number)>64:
        return None
    s=re.sub(r"\s+","",serie).upper()
    n=re.sub(r"\s+","",number)
    return s+n if re.fullmatch(r"[A-Z]{2}",s) and re.fullmatch(r"[0-9]{6}",n) else None
