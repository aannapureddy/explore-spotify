// World geometry (world-atlas 110m, pinned) and ISO 3166 alpha-3 -> numeric lookup for the chart countries.
// world-atlas keys features by ISO numeric id ("076" = Brazil). Hong Kong and Singapore are too small for
// the 110m topology; the map draws them (and any other unmatched country) as dots at their lat/lon.
import * as topojson from "topojson";

export const WORLD_URL = "https://cdn.jsdelivr.net/npm/world-atlas@2.0.2/countries-110m.json";

export const ISO3_TO_NUMERIC = {
  ARE: "784", ARG: "032", AUS: "036", AUT: "040", BEL: "056", BGR: "100", BOL: "068", BRA: "076",
  CAN: "124", CHE: "756", CHL: "152", COL: "170", CRI: "188", CZE: "203", DEU: "276", DNK: "208",
  DOM: "214", ECU: "218", EGY: "818", ESP: "724", EST: "233", FIN: "246", FRA: "250", GBR: "826",
  GRC: "300", GTM: "320", HKG: "344", HND: "340", HUN: "348", IDN: "360", IND: "356", IRL: "372",
  ISL: "352", ISR: "376", ITA: "380", JPN: "392", KOR: "410", LTU: "440", LUX: "442", LVA: "428",
  MAR: "504", MEX: "484", MYS: "458", NIC: "558", NLD: "528", NOR: "578", NZL: "554", PAN: "591",
  PER: "604", PHL: "608", POL: "616", PRT: "620", PRY: "600", ROU: "642", RUS: "643", SAU: "682",
  SGP: "702", SLV: "222", SVK: "703", SWE: "752", THA: "764", TUR: "792", TWN: "158", UKR: "804",
  URY: "858", USA: "840", VNM: "704", ZAF: "710",
};

let worldPromise;

/** GeoJSON features of every country except Antarctica. */
export function getWorld() {
  worldPromise ??= fetch(WORLD_URL)
    .then((r) => {
      if (!r.ok) throw new Error(`world-atlas: HTTP ${r.status}`);
      return r.json();
    })
    .then((topo) => topojson.feature(topo, topo.objects.countries).features.filter((f) => f.id !== "010"));
  return worldPromise;
}
