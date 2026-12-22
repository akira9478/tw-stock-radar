"""Optional extension plugins (headless K-line chart generator & Telegram/Discord notifications)."""

from .notifier import HeadlessChartNotifier

__all__ = ["HeadlessChartNotifier"]
