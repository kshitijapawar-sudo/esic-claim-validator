import sqlite3

def check_schema():
    conn = sqlite3.connect('cghs_new.sqlite')
    c = conn.cursor()
    c.execute("SELECT sql FROM sqlite_master WHERE type='table';")
    for row in c.fetchall():
        print(row[0])
    conn.close()

if __name__ == "__main__":
    check_schema()
