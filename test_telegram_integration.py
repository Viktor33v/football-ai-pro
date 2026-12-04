from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

import commands


class TelegramIntegrationTests(unittest.TestCase):
    def setUp(self):
        now = datetime.now(timezone.utc)
        kickoff = now + timedelta(hours=2)
        self.row = {
            "home": "Manchester United FC", "away": "Brentford FC", "market": "ТБ 2.5",
            "kickoff": kickoff.isoformat(), "date": kickoff.date().isoformat(), "fixture_id": 123,
            "competition": "PL", "group": "goals", "p": .7, "sample": [15, 16], "selected": True,
            "schedule": {"status": "verified", "source": "ESPN"},
        }
        self.snapshot = {"created": now.isoformat(), "rows": [self.row],
                         "diagnostics": {"ТБ 2.5": {"model": .23, "baseline": .24, "n": 140}}}

    def test_analysis_and_command_delivery(self):
        updates = [
            {"update_id": 1, "message": {"chat": {"id": 8, "type": "private"}, "text": "/help"}},
            {"update_id": 2, "message": {"chat": {"id": 7, "type": "group"}, "text": "/help"}},
            {"update_id": 3, "message": {"chat": {"id": 7, "type": "private"},
                                       "text": "/analyze Манчестер Юнайтед — Брентфорд"}},
        ]
        pending = iter((updates, [], []))

        def telegram(method, **kwargs):
            return next(pending) if method == "getUpdates" else {}

        with (patch.dict("os.environ", {"TELEGRAM_CHAT_ID": "7", "TELEGRAM_CONTINUOUS": "0",
                                        "TELEGRAM_DIAGNOSTIC": "0"}),
              patch.object(commands, "telegram", side_effect=telegram) as mock,
              patch.object(commands, "local_load", side_effect=lambda path, default:
                           self.snapshot if path == "state/snapshot.json" else default)):
            commands.run()
        sent = [call.kwargs for call in mock.call_args_list if call.args[0] == "sendMessage"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["chat_id"], 7)
        self.assertIn("Английская Премьер-лига", sent[0]["text"])
        self.assertIn("подтверждено ESPN", sent[0]["text"])
        self.assertIn("Бишкек", sent[0]["text"])
        self.assertIn("0.2300/0.2400", sent[0]["text"])
        self.assertEqual(mock.call_args_list[-1].kwargs["offset"], 4)

    def test_csv_join_requires_same_league_and_verified_time(self):
        csv_row = dict(self.row, home="Man Utd", away="Brentford", kickoff=None,
                       competition=None, league="ENG_1_premier-league", schedule=None)
        self.assertEqual(commands.reconcile([self.row, csv_row])[1]["kickoff"], self.row["kickoff"])
        wrong = dict(csv_row, league="ENG_2_championship")
        self.assertIsNone(commands.reconcile([self.row, wrong])[1]["kickoff"])
        unverified = dict(self.row, schedule={"status": "unavailable"})
        self.assertIsNone(commands.reconcile([unverified, csv_row])[1]["kickoff"])

    def test_failed_command_does_not_block_the_next_update(self):
        updates = [
            {"update_id": i, "message": {"chat": {"id": 7, "type": "private"}, "text": text}}
            for i, text in ((1, "/match broken"), (2, "/status"))
        ]
        batches = iter((updates, [], []))

        def telegram(method, **kwargs):
            return next(batches) if method == "getUpdates" else {}

        with (patch.dict("os.environ", {"TELEGRAM_CHAT_ID": "7", "TELEGRAM_DIAGNOSTIC": "0"}),
              patch.object(commands, "answer", side_effect=[ValueError("private data"), "OK"]),
              patch.object(commands, "telegram", side_effect=telegram) as api,
              patch("builtins.print") as output):
            commands.run()
        sent = [call.kwargs["text"] for call in api.call_args_list if call.args[0] == "sendMessage"]
        self.assertEqual(sent, ["Не удалось обработать команду. Попробуйте позже.", "OK"])
        self.assertNotIn("private data", str(output.call_args_list))
        self.assertEqual(api.call_args_list[-1].kwargs["offset"], 3)

    def test_all_seven_buttons_route_to_their_commands(self):
        expected = {"Сегодня": "/today", "Завтра": "/tomorrow", "Голы": "/goals",
                    "Обе забьют": "/btts", "Фора": "/handicap", "Угловые": "/corners",
                    "Карточки": "/cards"}
        labels = [button["text"] for line in commands.keyboard()["keyboard"] for button in line]
        self.assertCountEqual(labels, expected.keys())
        with patch.object(commands, "local_load", side_effect=lambda path, default:
                          self.snapshot if path == "state/snapshot.json" else default):
            for label in labels:
                with self.subTest(label=label):
                    output = commands.answer(label)
                    self.assertTrue(output.strip())
                    self.assertEqual(output, commands.answer(expected[label]))
