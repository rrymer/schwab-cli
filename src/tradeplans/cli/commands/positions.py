"""positions command handlers."""
from __future__ import annotations

import argparse
from tradeplans import conf
from tradeplans.cli.errors import CommandError


def run(args: argparse.Namespace) -> int:
    if args.command == "positions":
        if args.positions_command == "list":
            from tradeplans.portfolio.positions import list_positions

            list_positions(as_json=args.json, include_ids=args.include_ids,
                           show_technicals=args.technicals)
            return 0

        if args.positions_command == "funds":
            from tradeplans.portfolio.funds import show_funds

            show_funds(as_json=args.json)
            return 0

        if args.positions_command == "add":
            if args.plan is not None:
                if any(value is not None for value in (args.symbol, args.instruction, args.quantity)):
                    raise CommandError("--plan cannot be combined with symbol, instruction or quantity")
                if (args.asset_type != conf.DEFAULT_ASSET_TYPE
                    or args.order_type != conf.DEFAULT_ORDER_TYPE
                    or args.price is not None
                    or args.session != conf.DEFAULT_SESSION
                    or args.duration != conf.DEFAULT_DURATION):
                    raise CommandError("--plan cannot be combined with single-leg order options")
                from tradeplans.strategy.utils import preview_trade_plan
                preview_trade_plan(args.plan, submit=args.submit, gmail_notify=args.gmail_notify)
                return 0
            if args.symbol is None or args.instruction is None or args.quantity is None:
                raise CommandError("positions add requires SYMBOL INSTRUCTION QUANTITY or --plan PATH")
            from tradeplans.brokers.schwab.orders import add_position

            add_position(
                symbol=args.symbol,
                asset_type=args.asset_type,
                instruction=args.instruction,
                quantity=args.quantity,
                order_type=args.order_type,
                price=args.price,
                session=args.session,
                duration=args.duration,
                submit=args.submit, gmail_notify=args.gmail_notify,
            )
            return 0

        if args.positions_command == "monitor":
            from tradeplans.monitoring.positions import monitor

            monitor(
                position_id=args.position_id,
                interval=args.interval,
                once=args.once,
                include_ids=args.include_ids,
                in_place=args.in_place,
                show_technicals=args.technicals,
            )
            return 0
    raise CommandError("Unknown command")
