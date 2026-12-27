from fastapi.testclient import TestClient

from app.api import app
from app.es import explore as es_explore
from scripts.es import build_chunks
from scripts.es.build_explore import build_idioms, build_verbs

client = TestClient(app)


def test_stem_pattern_uses_the_simple_present_and_keeps_pronominal_forms():
    def verb(word, *forms):
        return {
            "reading": word, "pos": "verb", "wf_score": 1,
            "inflected_forms": [{"form": tag, "surface": form} for tag, form in forms],
        }

    present = "first-person singular indicative present"
    records = {row["word"]: row for row in build_verbs([
        verb("pensar", (f"{present} perfect", "pienso")),
        verb("dormirse", (present, "me duermo")),
        verb("pedir", (present, "pido")),
        verb("oír"),
        verb("darse cuenta", (present, "me doy cuenta")),
    ])}
    assert "pattern" not in records["pensar"]
    assert records["dormirse"]["pattern"] == "o-ue"
    assert records["dormirse"]["form"] == "me duermo"
    assert records["dormirse"]["pronominal"]
    assert records["pedir"]["pattern"] == "e-i"
    assert records["oír"]["ending"] == "ir"
    assert not records["oír"].get("has_conjugations")
    assert "darse cuenta" not in records


def test_idioms_use_the_tagged_sense_and_reviewed_spanish_meaning():
    rows = build_idioms(
        [
            {"word": "meter la pata", "pos": "phrase", "senses": [
                {"glosses": ["Meter una pata en un lugar."]},
                {"glosses": ["Cometer un error."]},
            ]},
            {"word": "tener hambre", "pos": "phrase", "senses": [{"glosses": ["Sentir hambre."]}]},
        ],
        [{"word": "tirar la casa por la ventana", "pos": "verb", "senses": [
            {"glosses": ["to throw a house out a window"]},
            {"tags": ["idiomatic"], "glosses": ["to spare no expense"]},
        ]}],
    )
    assert [row["word"] for row in rows] == ["meter la pata", "tirar la casa por la ventana"]
    assert rows[0]["gloss_es"] == "Cometer un error."
    assert rows[0]["example"]
    assert rows[1]["source"] == "en"
    assert rows[1]["gloss_en"] == "to spare no expense"


def test_explore_api_filters_and_paginates_production_indexes():
    verbs = client.get("/es/explore/verbs", params={"q": "pensar", "ending": "ar", "pattern": "e-ie"}).json()
    assert verbs["results"][0]["word"] == "pensar"
    assert verbs["results"][0]["form"] == "pienso"
    assert verbs["results"][0]["has_conjugations"]

    proverbs = client.get("/es/explore/idioms", params={"q": "MAS vale tarde", "kind": "proverb"}).json()
    assert proverbs["results"][0]["word"] == "más vale tarde que nunca"
    assert proverbs["results"][0]["gloss_es"]
    assert proverbs["results"][0]["gloss_en"]
    assert client.get("/es/explore/idioms", params={"q": "mas vale tarde"}).json()["total"] == 0

    first = client.get("/es/explore/verbs").json()
    second = client.get("/es/explore/verbs", params={"page": 2}).json()
    assert len(first["results"]) == len(second["results"]) == 20
    assert not {row["word"] for row in first["results"]} & {row["word"] for row in second["results"]}
    assert client.get("/es/explore/verbs", params={"page": 10_000}).json()["page"] == first["pages"]


def test_lite_explore_tiles_and_full_switch_keep_the_spanish_view():
    home = client.get("/es/lite").text
    assert 'href="/es/lite/verbs"' in home
    assert 'href="/es/lite/idioms"' in home
    assert 'class="browse-grid"' in home
    assert "two-up" not in home

    verbs = client.get(
        "/es/lite/verbs",
        params={"q": "pensar", "pattern": "e-ie"},
        headers={"x-reikun-host": "www.reikun.app"},
    ).text
    assert 'href="/es/lite/conjugations?word=pensar"' in verbs
    assert 'href="/es/lite/search?q=pensar"' in verbs
    assert '<p class="conj-link">' in verbs
    assert "es.wiktionary.org/wiki/pensar" not in verbs
    assert "www.reikun.app/es/verbs?q=pensar&amp;pattern=e-ie" in verbs
    assert 'value="e-ie" selected' in verbs
    assert "pienso" in verbs

    proverbs = client.get(
        "/es/lite/idioms?kind=proverb&q=mas+vale+tarde",
        headers={"cookie": "lite_lang=es", "x-reikun-host": "www.reikun.app"},
    ).text
    assert "más vale tarde que nunca" in proverbs
    assert "Ejemplo original" in proverbs
    assert 'name="kind" value="proverb"' in proverbs
    assert "www.reikun.app/es/idioms?kind=proverb&amp;q=mas+vale+tarde" in proverbs
    assert 'aria-current="page">Refranes' in proverbs


def test_missing_index_is_an_outage_and_recovers_when_restored(monkeypatch, tmp_path):
    monkeypatch.setattr(es_explore, "_DATA", tmp_path)
    es_explore._index.cache_clear()
    try:
        assert client.get("/es/explore/verbs").status_code == 503
        lite = client.get("/es/lite/verbs")
        assert lite.status_code == 503
        assert lite.headers["content-type"].startswith("text/html")
        (tmp_path / "verbs.json").write_text(
            '[{"word":"pensar","ending":"ar","pattern":"e-ie","form":"pienso"}]', encoding="utf-8",
        )
        response = client.get("/es/explore/verbs", params={"ending": "ar", "pattern": "e-ie"})
        assert response.status_code == 200
        assert response.json()["results"][0]["word"] == "pensar"
    finally:
        es_explore._index.cache_clear()


def test_chunk_without_english_match_keeps_native_definition():
    chunk = build_chunks._chunk({"word": "popular", "pos": "verb", "senses": [{"glosses": ["Hacer popular."]}]})
    assert chunk["definitions_es"] == ["Hacer popular."]


def test_punctuation_only_query_matches_nothing():
    assert es_explore.es_explore_page("idioms", q="!?")["total"] == 0
