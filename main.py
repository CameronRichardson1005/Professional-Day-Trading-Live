import getpass
import logging
import sys
from datetime import date

from trading_bot.bot import TradingBot
from trading_bot.market_calendar import nyse_trading_dates
from trading_bot.utils import setup_logging


AVAILABLE_MODES = (
    "market-day",
    "backfill",
    "scanner-realized-research",
    "signal-quality-backfill",
    "test",
    "smoke",
    "preflight",
    "live",
    "live-dry-run",
    "webull-approval-request",
    "webull-approval-confirm",
    "webull-paper-submit",
    "webull-order-reconcile",
    "webull-pnl",
    "production",
)


def print_available_modes() -> None:
    print(
        "Available modes: "
        + ", ".join(AVAILABLE_MODES)
    )


def main() -> int:
    log_path = setup_logging()

    print(f"Log file: {log_path}")

    mode = (
        sys.argv[1].lower()
        if len(sys.argv) > 1
        else "test"
    )

    try:
        # -----------------------------------------
        # Market-calendar utility
        # -----------------------------------------
        if mode == "market-day":
            if len(sys.argv) > 3:
                print(
                    "Usage: python main.py market-day "
                    "[YYYY-MM-DD]"
                )
                return 2

            try:
                check_date = (
                    date.fromisoformat(sys.argv[2])
                    if len(sys.argv) == 3
                    else date.today()
                )
            except ValueError:
                print(
                    "Market date must use YYYY-MM-DD."
                )
                return 1

            trading_dates = nyse_trading_dates(
                check_date,
                check_date,
            )

            if trading_dates:
                print(
                    "NYSE is scheduled to trade on "
                    f"{check_date.isoformat()}."
                )
                return 0

            print(
                "NYSE is closed on "
                f"{check_date.isoformat()}."
            )
            return 2

        if mode == "webull-order-reconcile" and len(sys.argv) not in {2, 3}:
            print(
                "Usage: python main.py "
                "webull-order-reconcile [CLIENT_ORDER_ID]"
            )
            return 2

        bot = TradingBot()

        # -----------------------------------------
        # Local connection / validation modes
        # -----------------------------------------
        if mode == "scanner-realized-research":
            if len(sys.argv) != 4:
                print(
                    "Usage: python main.py "
                    "scanner-realized-research "
                    "START_DATE END_DATE"
                )
                return 2

            bot.run_scanner_realized_research(
                sys.argv[2],
                sys.argv[3],
            )

        elif mode == "signal-quality-backfill":
            if len(sys.argv) != 4:
                print(
                    "Usage: python main.py signal-quality-backfill "
                    "START_DATE END_DATE"
                )
                return 2

            try:
                start_date = date.fromisoformat(sys.argv[2])
                end_date = date.fromisoformat(sys.argv[3])
            except ValueError:
                print("Signal Quality dates must use YYYY-MM-DD.")
                return 2

            if start_date > end_date:
                print(
                    "Signal Quality start date must not be after "
                    "the end date."
                )
                return 2

            result = bot.run_signal_quality_backfill(
                sys.argv[2],
                sys.argv[3],
            )
            print()
            print("SIGNAL QUALITY BACKFILL COMPLETE")
            print("--------------------------------")
            print("SHADOW RESEARCH ONLY")
            print("NO PRODUCTION TRADING BEHAVIOR CHANGED")
            print(f"Dataset rows: {result['dataset_rows']}")
            print(f"Scored rows: {result['scored_rows']}")
            print(f"Unscored rows: {result['unscored_rows']}")
            print(f"Dataset: {result['dataset_path']}")
            print(f"Walk-forward: {result['walk_forward_path']}")
            print(f"Summary: {result['summary_path']}")
            print(f"Model: {result['model_path']}")

        elif mode == "test":
            bot.run()

        elif mode == "smoke":
            if len(sys.argv) > 3:
                print(
                    "Usage: python main.py smoke "
                    "[YYYY-MM-DD]"
                )
                return 2

            date_str = (
                sys.argv[2]
                if len(sys.argv) == 3
                else None
            )

            succeeded = bot.run_scanner_smoke(
                date_str=date_str
            )

            if not succeeded:
                return 1

        elif mode == "preflight":
            if len(sys.argv) > 3:
                print(
                    "Usage: python main.py preflight "
                    "[YYYY-MM-DD]"
                )
                return 2

            date_str = (
                sys.argv[2]
                if len(sys.argv) == 3
                else None
            )

            succeeded = bot.run_preflight(
                date_str=date_str
            )

            if not succeeded:
                return 1

        # -----------------------------------------
        # Native-timeframe live workflow:
        # Manipulation uses the Webull native 15Min opening candle.
        # -----------------------------------------
        elif mode == "live":
            if len(sys.argv) != 2:
                print(
                    "Usage: python main.py live"
                )
                return 2

            bot.run_live_tracker()

        elif mode == "live-dry-run":
            if len(sys.argv) != 2:
                print(
                    "Usage: python main.py "
                    "live-dry-run"
                )
                return 2

            bot.run_live_tracker(
                write_sheets=False,
                publish_dashboard=False,
            )

        # -----------------------------------------
        # Webull preview approval
        #
        # These commands cannot submit a real
        # Webull broker order.
        # -----------------------------------------
        elif mode == "webull-approval-request":
            if len(sys.argv) != 3:
                print(
                    "Usage: python main.py "
                    "webull-approval-request SYMBOL"
                )
                return 2

            try:
                ticket = (
                    bot.request_webull_approval(
                        sys.argv[2]
                    )
                )
            except Exception as error:
                print(
                    "Webull approval request rejected: "
                    f"{error}"
                )
                return 1

            # Deliberately bypass normal logging so
            # the one-time token is shown only in
            # the local terminal.
            sys.__stdout__.write(
                "\nWEBULL PREVIEW APPROVAL CREATED\n"
                "--------------------------------\n"
                f"Symbol: {ticket.symbol}\n"
                f"Quantity: {ticket.quantity}\n"
                "Limit price: "
                f"${ticket.limit_price:.4f}\n"
                "Proposed exposure: "
                f"${ticket.proposed_exposure:.2f}\n"
                "Expires: "
                f"{ticket.expires_at.isoformat()}\n"
                "Approval ID: "
                f"{ticket.approval_id}\n"
                "One-time approval token:\n"
                f"{ticket.approval_token}\n"
                "\nNOT SUBMITTED — "
                "KILL SWITCH ACTIVE\n"
            )
            sys.__stdout__.flush()

        elif mode == "webull-approval-confirm":
            if len(sys.argv) != 3:
                print(
                    "Usage: python main.py "
                    "webull-approval-confirm "
                    "APPROVAL_ID"
                )
                return 2

            approval_token = getpass.getpass(
                "One-time approval token: "
            )

            try:
                status = (
                    bot.confirm_webull_approval(
                        approval_id=sys.argv[2],
                        approval_token=(
                            approval_token
                        ),
                    )
                )
            except Exception as error:
                print(
                    "Webull approval confirmation "
                    f"rejected: {error}"
                )
                return 1

            print()
            print("WEBULL APPROVAL CONFIRMED")
            print("--------------------------------")
            print(f"Status: {status}")
            print(
                "NO WEBULL BROKER ORDER "
                "WAS SUBMITTED"
            )

        # -----------------------------------------
        # Local paper ledger only
        # -----------------------------------------
        elif mode == "webull-paper-submit":
            if len(sys.argv) != 4:
                print(
                    "Usage: python main.py "
                    "webull-paper-submit "
                    "SYMBOL APPROVAL_ID"
                )
                return 2

            approval_token = getpass.getpass(
                "One-time approval token: "
            )

            try:
                paper_order = (
                    bot.submit_webull_paper_order(
                        symbol=sys.argv[2],
                        approval_id=sys.argv[3],
                        approval_token=(
                            approval_token
                        ),
                    )
                )
            except Exception as error:
                print(
                    "Webull paper submission "
                    f"rejected: {error}"
                )
                return 1

            print()
            print("WEBULL PAPER ORDER RECORDED")
            print("--------------------------------")
            print(
                "Paper order ID: "
                f"{paper_order.paper_order_id}"
            )
            print(
                f"Symbol: {paper_order.symbol}"
            )
            print(
                f"Side: {paper_order.side}"
            )
            print(
                f"Quantity: {paper_order.quantity}"
            )
            print(
                "Limit price: "
                f"${paper_order.limit_price:.4f}"
            )
            print(
                "Proposed exposure: "
                f"${paper_order.proposed_exposure:.2f}"
            )
            print(
                f"Status: {paper_order.status}"
            )
            print(
                "Safety result: "
                f"{paper_order.safety_reason}"
            )
            print("LOCAL PAPER LEDGER ONLY")
            print(
                "NO WEBULL BROKER ORDER "
                "WAS SUBMITTED"
            )

        # -----------------------------------------
        # Read-only tracked Webull order reconciliation
        # -----------------------------------------
        elif mode == "webull-order-reconcile":
            client_order_id = (
                sys.argv[2]
                if len(sys.argv) == 3
                else None
            )

            try:
                results = bot.reconcile_webull_orders(
                    client_order_id
                )
            except Exception:
                print("Webull order reconciliation failed.")
                return 1

            for result in results:
                print(
                    f"{result.client_order_id} "
                    f"{result.symbol} "
                    f"{result.previous_state} -> "
                    f"{result.current_state} "
                    f"{result.outcome}"
                )

            return (
                0
                if all(
                    result.outcome == "RECONCILED"
                    for result in results
                )
                else 1
            )

        # -----------------------------------------
        # Read-only Webull trade-history P&L
        # -----------------------------------------
        elif mode == "webull-pnl":
            if len(sys.argv) != 3:
                print(
                    "Usage: python main.py "
                    "webull-pnl YYYY-MM-DD"
                )
                return 2

            date_str = sys.argv[2]

            try:
                result = (
                    bot.write_webull_daily_pnl(
                        date_str=date_str,
                    )
                )
            except Exception as error:
                print(
                    "Webull P&L import failed: "
                    f"{error}"
                )
                return 1

            summary = result["summary"]

            print()
            print(
                "WEBULL DAILY P&L "
                "IMPORT COMPLETE"
            )
            print("--------------------------------")
            print(
                f"Trading date: {summary.date}"
            )
            print(
                "Closed trades: "
                f"{summary.closed_trades}"
            )
            print(
                "Winning trades: "
                f"{summary.winning_trades}"
            )
            print(
                "Losing trades: "
                f"{summary.losing_trades}"
            )
            print(
                "Gross realized P&L: "
                f"${summary.realized_pnl:.2f}"
            )
            print(
                "READ-ONLY WEBULL ORDER HISTORY"
            )
            print(
                "NO WEBULL BROKER ORDER "
                "WAS SUBMITTED"
            )

        # -----------------------------------------
        # Historical Google Sheets backfill
        # -----------------------------------------
        elif mode == "backfill":
            if len(sys.argv) != 3:
                print(
                    "Usage: python main.py "
                    "backfill YYYY-MM-DD"
                )
                return 2

            date_str = sys.argv[2]

            try:
                trading_date = date.fromisoformat(
                    date_str
                )
            except ValueError:
                print(
                    "Backfill date must use YYYY-MM-DD."
                )
                return 2

            if not nyse_trading_dates(
                trading_date,
                trading_date,
            ):
                print(
                    "Backfill rejected: NYSE was "
                    f"closed on {date_str}."
                )
                return 2

            try:
                result = bot.run_historical_backfill(
                    date_str=date_str,
                )
            except Exception as error:
                print(
                    "Historical backfill failed: "
                    f"{error}"
                )
                return 1

            print()
            print(
                "HISTORICAL GOOGLE SHEETS "
                "BACKFILL COMPLETE"
            )
            print("--------------------------------")
            print(f"Trading date: {date_str}")
            print(
                "Selected symbols: "
                + ", ".join(
                    result["selected_symbols"]
                )
            )
            print(
                "Manipulation INVEST: "
                + (
                    ", ".join(
                        result["manipulation"]
                    )
                    if result["manipulation"]
                    else "None"
                )
            )
            print(
                "Google Sheets rows were reconciled "
                "by trading date."
            )

        # -----------------------------------------
        # Production wrapper
        # -----------------------------------------
        elif mode == "production":
            if len(sys.argv) != 2:
                print(
                    "Usage: python main.py production"
                )
                return 2

            bot.run_production()

        else:
            print(f"Unknown mode: {mode}")
            print_available_modes()
            return 2

    except KeyboardInterrupt:
        print("Bot stopped by user.")
        return 130

    except Exception:
        logging.getLogger(
            "trading_bot"
        ).exception(
            "Bot workflow failed."
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
