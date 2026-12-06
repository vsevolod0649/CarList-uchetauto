"""Create the local MySQL database and its base tables."""
import os
from pathlib import Path

import pymysql


def main():
    name = os.getenv("DB_NAME", "uchetauto")
    identifier = "`" + name.replace("`", "``") + "`"
    with pymysql.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", "root"),
        charset="utf8mb4",
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE IF NOT EXISTS {identifier} CHARACTER SET utf8mb4")
            connection.select_db(name)
            schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8-sig")
            for statement in schema.split(";"):
                if statement.strip():
                    cursor.execute(statement)
        connection.commit()
    print(f"База {name} готова.")


if __name__ == "__main__":
    main()
