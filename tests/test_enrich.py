"""Punkt rozszerzeń: pre_chain/post_chain na syntetycznym świecie."""
from types import SimpleNamespace

import pytest

import synthetic
from rzeki_geo import build, pipeline
from rzeki_geo.lookup import GeoDB


def test_enricher_sets_qid_name_hint_summary_station(tmp_path):
    seen = {}

    def pre_chain(ctx):
        mala = next(c for c in ctx.iter_courses(named_only=True) if c.name == "Mała")
        ctx.set_qid(mala.id, "Q1")
        rud = [c for c in ctx.iter_courses(named_only=True) if c.name == "Rudawka"]
        lonlat = synthetic.ll(-3000, -2000)
        r2 = ctx.find_course("Rudawka", lonlat[1], lonlat[0])
        assert r2 in [c.id for c in rud]
        ctx.add_mouth_hint(r2, "Q1", source="p403", mode="override")
        ditch = next(c for c in ctx.iter_courses() if c.name is None and c.kind == "ditch")
        ctx.set_name(ditch.id, "Rów Melioracyjny A", "bdot")
        seen["r2"] = r2

    def post_chain(ctx):
        mala = next(c for c in ctx.iter_courses(named_only=True) if c.name == "Mała")
        ctx.set_summary(mala.id, "Mała – rzeczka.", "Mała (rzeka)", 123)
        ctx.add_station(mala.id, "150000000", 12.0, True)
        with pytest.raises(RuntimeError):
            ctx.set_qid(mala.id, "Q2")

    st = pipeline.run_data(synthetic.world(), tmp_path, [SimpleNamespace(__name__="t", pre_chain=pre_chain,
                                                                        post_chain=post_chain)],
                           log=lambda *a: None)
    db = GeoDB(str(build.build(st, tmp_path / "out", "20260101", log=lambda *a: None)))
    card = db.course("Q1")
    assert card["name"] == "Mała" and card["summary"]["revision"] == 123
    assert card["stations"][0]["station_id"] == "150000000" and card["stations"][0]["on_course"]
    r2 = db.describe(seen["r2"])
    assert [c["name"] for c in r2["chain"]] == ["Mała", "Wielka"] and r2["mouth_source"] == "p403"
    # stacja „pierwsza w dół łańcucha” dla Rudawki 2
    assert r2["stations"][0]["on_course"] is False
    lon, lat = synthetic.ll(-500, 2010)
    c = db.nearby(lat, lon, 10)["candidates"][0]
    assert c["name"] == "Rów Melioracyjny A" and c["name_source"] == "bdot"


def test_renamed_bdot_course_keeps_gugik_attribution(tmp_path):
    """#17: nazwa z BDOT10k zmieniona na nazwę z Wikidata zostaje w ``alt_names`` – podpis GUGiK też zostaje."""
    ids = {}

    def pre_chain(ctx):
        a, b = [c for c in ctx.iter_courses(named_only=True) if c.name == "Rudawka"][:2]
        a.name_source = "bdot"
        for c in (a, b):
            ctx.set_name(c.id, "Rudawa", "wikidata")
        ids["bdot"], ids["osm"] = a.id, b.id

    st = pipeline.run_data(synthetic.world(), tmp_path, [SimpleNamespace(__name__="t", pre_chain=pre_chain)],
                           log=lambda *a: None)
    db = GeoDB(str(build.build(st, tmp_path / "out", "20260101", log=lambda *a: None)))
    db.attribution_bdot = "Źródło: BDOT10k, PRNG – GUGiK"
    row = db._course_row(ids["bdot"])
    assert row["alt_names"] == ["Rudawka"] and row["name_source"] == "wikidata" and row["gugik"]
    assert "GUGiK" in db.attribution_for([ids["bdot"]]) and "GUGiK" not in db.attribution_for([ids["osm"]])
