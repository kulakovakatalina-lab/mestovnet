from parser import _merge_events


def test_artist_poster_and_description_precede_recent_venue():
    band = dict(source_url="https://t.me/hp_band/102", source_channel="hp_band",
                post_date="2026-12-09", description="Описание группы", image="/group.jpg")
    venue = dict(source_url="https://t.me/rocknroll_92/8100", source_channel="rocknroll_92",
                 post_date="2026-12-13", description="Описание бара", image="/bar.jpg", time="22:00")
    row = _merge_events([venue, band])
    assert row["source_url"] == band["source_url"]
    assert row["image"] == band["image"]
    assert row["description"] == band["description"]
    assert row["time"] == "22:00"
    assert row["field_sources"]["description"] == band["source_url"]
    assert venue["source_url"] in row["additional_sources"]
    locked = _merge_events([dict(venue, image_locked=True), band])
    assert locked["image"] == venue["image"]


def test_full_merge_keeps_all_original_sources_and_editorial_provenance():
    from parser import _merge_group

    band = dict(id="822332d1", artist="Хай'Петри", source_url="https://t.me/hp_band/102",
                source_channel="hp_band", description="Проверено", editorial_fields=["description"])
    venue = dict(artist="Хай'Петри", source_url="https://t.me/rocknroll_92/8100",
                 source_channel="rocknroll_92", additional_sources=["https://example.com/older"])
    row = _merge_group([band, venue])
    assert venue["source_url"] in row["additional_sources"]
    assert "https://example.com/older" in row["additional_sources"]
    assert row["field_sources"]["description"] == band["source_url"]


def test_official_time_conflict_has_both_sources_and_requires_review():
    from moderation_queue import reasons

    band = dict(source_url="https://t.me/hp_band/103", source_channel="hp_band", time="20:00")
    venue = dict(source_url="https://t.me/rocknroll_92/8100", source_channel="rocknroll_92", time="21:00")
    row = _merge_events([band, venue])
    assert row["source_conflicts"][0]["values"] == {
        "20:00": [band["source_url"]], "21:00": [venue["source_url"]]}
    assert any("официальные источники" in reason for reason in reasons(row))


def test_site_cover_keeps_label_and_original_programme_during_merge():
    from parser import _merge_events

    cover = dict(source_url="https://t.me/rocknroll_82/1225", image="/cover.jpg",
                 image_locked=True, image_origin="mestov_cover", original_poster="/programme.jpg",
                 images=["/cover.jpg", "/programme.jpg"])
    row = _merge_events([cover, dict(source_url="https://example.com", image="/random.jpg")])
    assert (row["image"], row["image_origin"], row["original_poster"]) == (
        "/cover.jpg", "mestov_cover", "/programme.jpg")
