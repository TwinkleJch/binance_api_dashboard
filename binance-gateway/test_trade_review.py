import unittest

from trade_review import build_trade_review


class TradeReviewTest(unittest.TestCase):
    def test_review_groups_partial_fills_and_reconstructs_net_position(self):
        payload = build_trade_review(
            {
                'from': 100,
                'to': 200,
                'period': '7day',
                'latestTradeAt': 180,
                'data': [
                    {
                        'id': '1',
                        'orderId': '10',
                        'side': 'BUY',
                        'price': '100',
                        'qty': '0.4',
                        'time': 110,
                    },
                    {
                        'id': '2',
                        'orderId': '10',
                        'side': 'BUY',
                        'price': '110',
                        'qty': '0.6',
                        'time': 120,
                    },
                    {
                        'id': '3',
                        'orderId': '11',
                        'side': 'SELL',
                        'price': '120',
                        'qty': '0.2',
                        'time': 180,
                    },
                ],
                'history': {'state': 'ready'},
            },
            'BTCUSDT',
            [{'symbol': 'BTCUSDT', 'positionAmt': '0.8'}],
            190,
            False,
            True,
        )

        self.assertTrue(payload['positionAvailable'])
        self.assertEqual(payload['baseline'], '0.0')
        self.assertEqual(len(payload['trades']), 2)
        self.assertEqual(payload['trades'][0]['quantity'], '1.0')
        self.assertEqual(payload['trades'][0]['averagePrice'], '106')
        self.assertEqual((payload['trades'][0]['before'], payload['trades'][0]['after']), ('0.0', '1.0'))
        self.assertEqual((payload['trades'][1]['before'], payload['trades'][1]['after']), ('1.0', '0.8'))
        self.assertEqual(payload['steps'][-1], {'time': 180, 'position': '0.8'})

    def test_incomplete_history_hides_position_reconstruction(self):
        payload = build_trade_review(
            {
                'from': 100,
                'to': 200,
                'period': '7day',
                'latestTradeAt': 180,
                'data': [{
                    'id': '1',
                    'orderId': '10',
                    'side': 'BUY',
                    'price': '100',
                    'qty': '0.4',
                    'time': 110,
                }],
                'history': {'state': 'partial'},
            },
            'BTCUSDT',
            [{'symbol': 'BTCUSDT', 'positionAmt': '0.4'}],
            190,
            False,
            False,
        )

        self.assertFalse(payload['positionAvailable'])
        self.assertIsNone(payload['baseline'])
        self.assertNotIn('before', payload['trades'][0])
        self.assertEqual(payload['steps'], [])
