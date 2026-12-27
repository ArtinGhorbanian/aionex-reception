"""Interactive password recovery for the computer owner: python -m salon.recover_access.

There is no network endpoint, command-line password, default credential or auto
execution. OS filesystem access is the trust boundary for a local installation.
"""
import argparse
import getpass
from pathlib import Path
import sys

from .auth import OperatorAccounts
from .config import ROOT
from .store import Store


def main(argv=None):
    parser = argparse.ArgumentParser(description='بازیابی محلی رمز مدیر سالن')
    parser.add_argument('--data-dir', type=Path, default=ROOT / 'runtime/salon')
    arguments = parser.parse_args(argv)
    if not sys.stdin.isatty():
        parser.error('این ابزار را در ترمینال تعاملی همین رایانه اجرا کنید.')
    database = arguments.data_dir.resolve() / 'salon.db'
    if not database.is_file():
        parser.error('پایگاه دادهٔ سالن پیدا نشد؛ مسیر را بررسی کنید.')
    print('بازیابی رمز مدیر برای:', database)
    print('نشست‌های قبلی مدیر باطل می‌شوند؛ داده‌های سالن و حساب منشی حفظ می‌شوند.')
    if input('برای ادامه RESET را بنویسید: ').strip() != 'RESET':
        print('لغو شد.')
        return 1
    password = getpass.getpass('رمز جدید مدیر (۱۲ تا ۱۲۸ نویسه): ')
    repeated = getpass.getpass('تکرار رمز جدید: ')
    if password != repeated:
        print('دو رمز یکسان نیستند؛ تغییری انجام نشد.')
        return 1
    try:
        OperatorAccounts(Store(database)).recover_manager_locally(password)
    except ValueError as error:
        print(str(error))
        return 1
    print('رمز مدیر تغییر کرد. با رمز جدید وارد داشبورد شوید.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
