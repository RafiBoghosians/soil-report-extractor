"""The analyte catalog: one code per soil property, with names in the languages labs use.

The catalog is what makes reports from different labs comparable. A model may
propose a code, but only codes in this file are accepted, and each code limits
which units and value ranges are plausible. Adding a lab or a language usually
means adding aliases here, not changing prompts.

Ranges are deliberately wide: they catch unit and decimal mistakes (a value off
by 10x or 1000x), not unusual soils. Each range is in the canonical unit of its
dimension (see numbers.py).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Analyte:
    code: str
    label: str
    ranges: dict[str, tuple[float, float]]  # dimension -> plausible range in canonical unit
    aliases: tuple[str, ...] = field(default_factory=tuple)


MF, PA, CH, PC, NO = "mass_fraction", "per_area", "charge", "percent", "none"

_A = [
    # acidity, salinity
    Analyte("ph_water", "pH (water)", {NO: (2.5, 11)}, ("ph", "ph water", "ph h2o", "ph acqua", "ph (acqua)", "soil ph", "acidity (ph)", "ph-h2o", "ph wasser", "ph eau", "ph agua", "ph водный", "ph водн", "ռեակցիա ph", "ph ջրային")),
    Analyte("ph_cacl2", "pH (CaCl2)", {NO: (2.5, 11)}, ("ph cacl2", "ph-cacl2", "ph calcium chloride")),
    Analyte("ph_kcl", "pH (KCl)", {NO: (2.5, 11)}, ("ph kcl", "ph-kcl", "ph солевой", "ph сол")),
    Analyte("ph_buffer", "Buffer pH", {NO: (3, 9)}, ("buffer ph", "ph buffer", "smp buffer ph", "mehlich buffer ph")),
    Analyte("ec", "Electrical conductivity / salinity", {"conductivity": (0, 50)}, ("ec", "salinity", "salinita", "soluble salts", "electrical conductivity", "conducibilita", "conductivite", "leitfahigkeit", "salzgehalt", "электропроводность", "засоленность")),
    Analyte("acidity_exchangeable", "Exchangeable acidity", {CH: (0, 30)}, ("acidity", "exchangeable acidity", "acidita scambiabile", "гидролитическая кислотность")),
    # organic matter and carbon
    Analyte("organic_matter", "Organic matter", {MF: (0, 9e5)}, ("organic matter", "om", "sostanza organica", "organische stof", "humus", "matiere organique", "materia organica", "organische substanz", "гумус", "органическое вещество", "հումուս", "օրգանական նյութ")),
    Analyte("organic_carbon", "Organic carbon", {MF: (0, 6e5)}, ("c-organic", "organic carbon", "soc", "carbonio organico", "organische koolstof", "carbone organique", "carbono organico", "corg", "органический углерод")),
    Analyte("inorganic_carbon", "Inorganic carbon", {MF: (0, 2e5)}, ("c-inorganic", "inorganic carbon", "carbonio inorganico")),
    Analyte("soc_som_ratio", "SOC/SOM ratio", {NO: (0.2, 0.8)}, ("soc/som ratio", "soc/som")),
    Analyte("c_n_ratio", "C/N ratio", {NO: (1, 60)}, ("c/n", "c/n ratio", "rapporto c/n", "c/n verhouding")),
    Analyte("c_s_ratio", "C/S ratio", {NO: (1, 300)}, ("c/s ratio", "c/s")),
    # carbonates
    Analyte("carbonate_total", "Total carbonate (lime)", {MF: (0, 9e5)}, ("calcare totale", "carbonate lime", "total carbonate", "caco3", "calcium carbonate", "total lime", "koolzure kalk", "calcaire total", "carbonatos totales", "kalkgehalt", "карбонаты", "caco3 total")),
    Analyte("carbonate_active", "Active carbonate (lime)", {MF: (0, 5e5)}, ("calcare attivo", "active lime", "active carbonate", "calcaire actif", "caliza activa")),
    # texture
    Analyte("sand", "Sand", {PC: (0, 100)}, ("sand", "sabbia", "zand", "sable", "arena", "песок", "ավազ")),
    Analyte("silt", "Silt", {PC: (0, 100)}, ("silt", "limo", "leem", "limon", "schluff", "пыль", "տիղմ")),
    Analyte("clay", "Clay", {PC: (0, 100)}, ("clay", "argilla", "lutum", "klei", "argile", "arcilla", "ton", "глина", "կավ")),
    Analyte("fraction_lt16um", "Fraction < 16 µm", {PC: (0, 100)}, ("<16 µm", "< 16 µm", "fraction <16")),
    # cation exchange
    Analyte("cec", "Cation exchange capacity", {CH: (0.5, 120)}, ("cec", "c.s.c.", "csc", "cation exch. cap.", "cation exchange capacity", "capacita di scambio cationico", "kationenaustauschkapazitat", "cic", "емкость катионного обмена", "еко")),
    Analyte("base_saturation", "CEC saturation (base saturation)", {PC: (0, 100)}, ("cec-saturation", "base saturation", "saturazione basica", "basensattigung")),
    Analyte("ca_saturation", "Ca saturation of CEC", {PC: (0, 100)}, ("ca-saturation", "ca saturation", "% saturation ca", "saturation ca")),
    Analyte("mg_saturation", "Mg saturation of CEC", {PC: (0, 100)}, ("mg-saturation", "mg saturation", "saturation mg")),
    Analyte("k_saturation", "K saturation of CEC", {PC: (0, 100)}, ("k-saturation", "k saturation", "saturation k")),
    Analyte("na_saturation", "Na saturation of CEC (ESP)", {PC: (0, 100)}, ("na-saturation", "na saturation", "esp", "exchangeable sodium percentage")),
    Analyte("h_saturation", "H saturation of CEC", {PC: (0, 100)}, ("h-saturation", "h saturation")),
    Analyte("al_saturation", "Al saturation of CEC", {PC: (0, 100)}, ("al-saturation", "al saturation")),
    Analyte("mg_k_ratio", "Mg/K ratio", {NO: (0, 100)}, ("mg/k", "mg / k", "rapporto mg/k")),
    # nitrogen
    Analyte("n_total", "Total nitrogen", {MF: (50, 4e4), PA: (100, 3e4)}, ("total n", "total nitrogen", "azoto totale", "total n stock", "total nitrogen stock", "stikstof totaal", "azote total", "nitrogeno total", "gesamtstickstoff", "общий азот", "ազոտ ընդհանուր")),
    Analyte("n_supplying_capacity", "N-supplying capacity", {PA: (0, 500)}, ("n-supplying capacity", "nlv", "stikstofleverend vermogen")),
    Analyte("n_mineral", "Mineral / nitrate nitrogen", {MF: (0, 1000), PA: (0, 1000)}, ("nitrate-n", "nitrate n", "no3-n", "mineral n", "nmin", "azoto nitrico", "нитратный азот", "легкогидролизуемый азот")),
    # sulphur
    Analyte("s_available", "Plant-available sulphur", {MF: (0, 2000), PA: (0, 2000)}, ("s-plant available", "available sulphur", "available sulfur", "s available", "zolfo")),
    Analyte("s_total", "Total sulphur", {MF: (0, 2e4), PA: (0, 2e4)}, ("total s stock", "total sulphur stock", "total sulphur", "total sulfur")),
    Analyte("s_supplying_capacity", "S-supplying capacity", {PA: (0, 300)}, ("s-supplying capacity",)),
    # phosphorus
    Analyte("p_available", "Plant-available phosphorus", {MF: (0, 3000), PA: (0, 3000)}, ("p-plant available", "available p", "p", "phosphorus", "phosphate", "fosforo assimilabile", "fosforo assim.", "fosforo assim", "p olsen", "olsen p", "mehlich 3 p", "p lb/a", "p-al", "p-cacl2", "phosphore assimilable", "fosforo disponible", "pflanzenverfugbares phosphat", "подвижный фосфор", "фосфор", "p2o5", "ֆոսֆոր")),
    Analyte("p_stock", "Phosphorus soil stock", {MF: (0, 5e4), PA: (0, 5000)}, ("p-soil stock", "p-al getal", "pal")),
    Analyte("p_supplying_capacity", "P-supplying capacity", {NO: (0, 200)}, ("p-supplying capacity", "p-buffering capacity", "pbc")),
    # cations
    Analyte("k_available", "Plant-available potassium", {MF: (0, 5000), PA: (0, 5000)}, ("k-plant available", "available k", "k-cacl2", "подвижный калий", "կալիում")),
    Analyte("k_exchangeable", "Exchangeable potassium", {MF: (0, 1e4), CH: (0, 10), PA: (0, 1e4)}, ("potassio scambiabile", "potassio sc.", "potassio sc", "exchangeable k", "k-soil stock", "potassium", "potash", "k", "potassium echangeable", "potasio intercambiable", "обменный калий", "калий", "k2o")),
    Analyte("ca_available", "Plant-available calcium", {MF: (0, 1e4), PA: (0, 1e4), "concentration_l": (0, 50)}, ("ca-plant available",)),
    Analyte("ca_exchangeable", "Exchangeable calcium", {MF: (0, 3e4), CH: (0, 100), PA: (0, 5e4)}, ("calcio scambiabile", "calcio sc.", "calcio sc", "exchangeable ca", "ca-soil stock", "calcium", "ca", "calcium echangeable", "calcio intercambiable", "обменный кальций", "кальций", "cao")),
    Analyte("mg_available", "Plant-available magnesium", {MF: (0, 5000), PA: (0, 5000)}, ("mg-plant available", "magnesium plant available")),
    Analyte("mg_exchangeable", "Exchangeable magnesium", {MF: (0, 1e4), CH: (0, 50), PA: (0, 1e4)}, ("magnesio scambiabile", "magnesio sc.", "magnesio sc", "exchangeable mg", "mg-soil stock", "magnesium", "mg", "magnesium echangeable", "magnesio intercambiable", "обменный магний", "магний", "mgo")),
    Analyte("na_available", "Plant-available sodium", {MF: (0, 5000), PA: (0, 5000)}, ("na-plant available",)),
    Analyte("na_exchangeable", "Exchangeable sodium", {MF: (0, 1e4), CH: (0, 50), PA: (0, 1e4)}, ("sodio scambiabile", "sodio sc.", "sodio sc", "exchangeable na", "na-soil stock", "sodium", "na", "обменный натрий", "натрий")),
    # micronutrients (plant-available unless stated otherwise)
    Analyte("fe_available", "Available iron", {MF: (0, 2000), PA: (0, 2000)}, ("ferro assimilabile", "ferro ass.", "ferro ass", "fe-plant available", "iron", "fe", "fer", "hierro", "железо")),
    Analyte("mn_available", "Available manganese", {MF: (0, 2000), PA: (0, 2000)}, ("manganese assimilabile", "manganese ass.", "manganese ass.mn", "mn-plant available", "manganese", "mn", "марганец")),
    Analyte("zn_available", "Available zinc", {MF: (0, 500), PA: (0, 500)}, ("zinco assimilabile", "zinco ass.", "zinco ass", "zn-plant available", "zinc", "zn", "цинк")),
    Analyte("cu_available", "Available copper", {MF: (0, 500), PA: (0, 500)}, ("rame assimilabile", "rame ass.", "rame ass", "cu-plant available", "copper", "cu", "cuivre", "cobre", "медь")),
    Analyte("b_available", "Available boron", {MF: (0, 100), PA: (0, 100)}, ("boro assimilabile", "boro ass.", "boro ass", "b-plant available", "boron", "b", "bore", "бор")),
    Analyte("mo_available", "Available molybdenum", {MF: (0, 50), PA: (0, 50)}, ("mo-plant available", "molybdenum", "mo")),
    Analyte("co_available", "Available cobalt", {MF: (0, 50), PA: (0, 50)}, ("co-plant available", "cobalt")),
    Analyte("se_available", "Available selenium", {MF: (0, 50), PA: (0, 50)}, ("se-plant available", "selenium")),
    Analyte("si_available", "Available silicon", {MF: (0, 5000), PA: (0, 5000)}, ("si-plant available", "silicon")),
    # soil biology
    Analyte("microbial_biomass", "Microbial biomass", {MF: (0, 5000)}, ("microbial biomass",)),
    Analyte("microbial_activity", "Microbial activity", {MF: (0, 500)}, ("microbial activity",)),
    Analyte("fungal_biomass", "Fungal biomass", {MF: (0, 5000)}, ("fungal biomass",)),
    Analyte("bacterial_biomass", "Bacterial biomass", {MF: (0, 5000)}, ("bacterial biomass",)),
    Analyte("fungal_bacterial_ratio", "Fungal/bacterial ratio", {NO: (0, 10)}, ("fungal/bacterial ratio",)),
    # soil physics
    Analyte("bulk_density", "Bulk density", {"density": (500, 2200)}, ("bulk density", "densita apparente", "dichtheid")),
    Analyte("soil_crumbling", "Soil crumbling score", {NO: (0, 10)}, ("soil crumbling",)),
    Analyte("soil_slaking", "Soil slaking score", {NO: (0, 10)}, ("soil slaking",)),
    Analyte("wind_erosion_risk", "Risk of wind erosion score", {NO: (0, 10)}, ("risk of wind erosion",)),
    Analyte("plant_available_water", "Plant-available water (moisture retention)", {"depth": (0, 1000)}, ("moisture retention cap.", "moisture retention capacity", "plant available water")),
    Analyte("field_capacity", "Field capacity (moisture)", {PC: (0, 100)}, ("field capacity", "capacita di campo")),
    Analyte("irrigation_point", "Irrigation point (moisture)", {PC: (0, 100)}, ("irrigation point",)),
    Analyte("wilting_point", "Wilting point (moisture)", {PC: (0, 100)}, ("wilting point", "punto di appassimento")),
]

CATALOG: dict[str, Analyte] = {a.code: a for a in _A}


def fold(text: str) -> str:
    """Lowercase, strip accents and collapse spaces, for alias matching."""
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = t.replace("₂", "2").replace("₅", "5").replace("₃", "3")
    return re.sub(r"\s+", " ", t).strip(" :.")


_ALIASES: list[tuple[str, str]] = sorted(
    ((fold(alias), a.code) for a in _A for alias in a.aliases), key=lambda x: -len(x[0])
)


def match_name(name: str) -> str | None:
    """Map a printed analyte name to a catalog code by its longest known alias."""
    f = fold(name)
    if not f:
        return None
    for alias, code in _ALIASES:
        if f == alias:
            return code
    for alias, code in _ALIASES:
        if len(alias) >= 4 and re.search(rf"(?<![\w]){re.escape(alias)}(?![\w])", f):
            return code
    return None


def codes_for_prompt() -> str:
    return "\n".join(f"{a.code}: {a.label}" for a in _A)
