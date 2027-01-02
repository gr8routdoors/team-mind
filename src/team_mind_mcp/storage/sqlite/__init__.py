"""The store that keeps each tenant's records in an SQLite file.

Only this package knows SQL. ``store`` has what the command line opens, and gives out
each tenant's records, which are in ``records``. ``system`` knows the tables that list
tenants and plugins. The other modules each know some of the tables for records, and
run inside the transactions of ``records``.
"""
