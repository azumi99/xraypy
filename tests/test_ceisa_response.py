import json
from datetime import UTC, datetime

from app import ceisa_response
from app.daily_report import manifest_groups, summarize

# Reported from production: a FAILED upload attempt followed by the CEISA status history.
HISTORY_WITH_FAILURE = [
    {"label": "FAILED", "waktu": "2026-12-14 16:37:28", "status": False,
     "message": "[UPLOAD_IMAGES] CEISA stored 1 of 4 images; 3 failed.",
     "response": {"statusProses": {"kode": 2, "nama": "Menunggu Upload", "label": "WAITING_UPLOAD"},
                  "totalFilesStored": 1, "totalFilesRequested": 4}, "http_status": 207},
    {"kode": 2, "nama": "Menunggu Upload", "label": "WAITING_UPLOAD", "waktu": "2026-12-14 16:57:52"},
    {"kode": 2, "nama": "Menunggu Upload", "label": "WAITING_UPLOAD", "waktu": "2026-12-14 16:57:53"},
    {"kode": 3, "nama": "Menunggu Pencocokan", "label": "WAITING_MATCHING", "waktu": "2026-12-14 16:57:53"},
    {"kode": 5, "nama": "Tercocokkan", "label": "MATCHED", "waktu": "2026-12-14 16:57:55"},
]


def test_history_with_failed_attempt_reports_the_latest_step():
    for response in (HISTORY_WITH_FAILURE, json.dumps(HISTORY_WITH_FAILURE),
                     ",".join(json.dumps(entry) for entry in HISTORY_WITH_FAILURE), {"data": HISTORY_WITH_FAILURE}):
        assert [step["code"] for step in ceisa_response.steps(response)] == [2, 2, 3, 5]
        assert ceisa_response.latest(response) == ("5 · Tercocokkan", "2026-12-14 16:57:55")


def test_failure_only_history_reports_the_failure_message():
    response = json.dumps(HISTORY_WITH_FAILURE[:1])
    assert ceisa_response.latest(response) == (
        "FAILED · [UPLOAD_IMAGES] CEISA stored 1 of 4 images; 3 failed.", "2026-12-14 16:37:28")


def test_cn1_message_plain_text_and_empty_responses():
    cn1 = '{"message":"Sukses Kirim Foto Xray","timestamp":"2026-12-08 17:40:24","code":200}'
    assert ceisa_response.latest(cn1) == ("Sukses Kirim Foto Xray", "2026-12-08 17:40:24")
    assert ceisa_response.latest('{"code":"200"}') == ('{"code":"200"}', None)
    assert ceisa_response.latest("QUEUED") == ("QUEUED", None)
    assert ceisa_response.latest(None) == (None, None)
    assert ceisa_response.steps([{"kode": -1, "nama": "x"}, {"kode": "a", "nama": "y"}, {"kode": 4}, {"kode": True, "nama": "z"}]) == []


def test_daily_report_parses_ceisa_history():
    capture = {"mawb": "M1", "hawb": "H1", "created_at": datetime(2026, 12, 14, tzinfo=UTC)}
    row, = summarize(manifest_groups([]), [
        {**capture, "part": 1, "parcel_id": 1, "status_ceisa": "MATCHED", "ceisa_response": json.dumps(HISTORY_WITH_FAILURE)},
        {**capture, "part": 2, "parcel_id": 2, "status_ceisa": "SUBMITED",
         "ceisa_response": '{"timestamp":"2026-12-14 09:00:00","message":"Berhasil"}'},
    ], {})
    assert (row["ceisa_response"], row["ceisa_response_at"]) == ("5 · Tercocokkan", "2026-12-14 16:57:55")
