from trading_bot.sheets_client import SheetsClient


def test_production_run_records_webull_as_data_source():
    client = object.__new__(SheetsClient)
    worksheet = object()
    captured = {}
    client.get_or_create_worksheet = lambda **kwargs: worksheet
    client._replace_date_rows = lambda **kwargs: captured.update(kwargs)
    client.format_worksheet = lambda target: None

    client.write_production_run("2026-08-20")

    row = captured["replacement_rows"][0]
    assert row[3] == "WEBULL"
