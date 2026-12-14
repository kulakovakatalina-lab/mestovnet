from parser import apply_source_corrections


def test_august_monthly_programme_does_not_mix_other_musicians():
    event = {"source_url": "https://t.me/rocknroll_92/7052", "date": "2026-08-07",
             "artist": "Максим Шеремет, Дуэт (Дмитрий Ванх", "source_city": "Симферополь"}
    apply_source_corrections(event)
    assert event["artist"] == "Максим Шеремет"
    assert event["venue"] == "Рок-н-рольщики (Севастополь)"
    other = {**event, "date": "2026-08-09", "artist": "Кавер-бенд"}
    apply_source_corrections(other)
    assert other["artist"] == "Кавер-бенд"
