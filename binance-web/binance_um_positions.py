"""查询币安 U 本位合约持仓和保证金。"""

import binance_positions


def main():
    return binance_positions.main(only_account='um')


if __name__ == '__main__':
    raise SystemExit(main())
