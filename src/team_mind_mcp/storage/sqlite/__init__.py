"""The store that keeps each tenant's records in an SQLite file.

Only this package knows SQL. ``adapter`` has what the rest of Team Mind calls. The
other modules each know some of the tables, and run inside the adapter's transactions.
"""
