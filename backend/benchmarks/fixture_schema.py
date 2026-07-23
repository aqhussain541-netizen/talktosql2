"""
Benchmark fixture database — a small, realistic, fully-deterministic SQLite
schema + seed data the benchmark suite runs every question against.

This file is NEW and lives entirely under backend/benchmarks/. It imports
nothing from app/ and is imported by nothing under app/ or tests/ — it has
zero effect on the running application. Its only job is to give the
benchmark suite something real to generate SQL against and execute SQL on,
independent of any customer's actual database.

Schema (deliberately covers every category in dataset.py — aggregations,
joins up to 4 tables deep, nested queries, date filtering, NULL handling,
ranking, GROUP BY/HAVING, window functions, and text search):

    departments(id, name, budget)
    employees(id, name, department_id, manager_id, salary, hire_date, email)
    customers(id, name, email, phone, city, signup_date)
    categories(id, name)
    products(id, name, category_id, price, description, in_stock)
    orders(id, customer_id, sales_rep_id, order_date, status)
    order_items(id, order_id, product_id, quantity, unit_price)
    reviews(id, product_id, customer_id, rating, comment, review_date)

Deliberately seeded with NULLs where a real schema would have them
(employees.manager_id for the top exec, customers.phone for some rows,
products.description for a few rows) so NULL-handling questions have a
real, meaningful answer rather than an empty result set.
"""
import sqlite3
from pathlib import Path

FIXTURE_PATH = Path(__file__).parent / "benchmark_fixture.db"

SCHEMA_SQL = """
CREATE TABLE departments (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    budget REAL
);

CREATE TABLE employees (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    department_id INTEGER REFERENCES departments(id),
    manager_id INTEGER REFERENCES employees(id),
    salary REAL,
    hire_date TEXT,
    email TEXT
);

CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT,
    phone TEXT,
    city TEXT,
    signup_date TEXT
);

CREATE TABLE categories (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category_id INTEGER REFERENCES categories(id),
    price REAL,
    description TEXT,
    in_stock INTEGER
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES customers(id),
    sales_rep_id INTEGER REFERENCES employees(id),
    order_date TEXT,
    status TEXT
);

CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER REFERENCES orders(id),
    product_id INTEGER REFERENCES products(id),
    quantity INTEGER,
    unit_price REAL
);

CREATE TABLE reviews (
    id INTEGER PRIMARY KEY,
    product_id INTEGER REFERENCES products(id),
    customer_id INTEGER REFERENCES customers(id),
    rating INTEGER,
    comment TEXT,
    review_date TEXT
);
"""

# Human-readable schema description handed to generate_sql as the semantic
# context -- the fixture is small enough that no schema-linking/trimming is
# needed, the whole thing is shown for every question (matching what the
# real app.semantic_layer.build_semantic_context assembles, just hand-built
# here rather than re-deriving it from a live DB introspection + glossary +
# relationship-analyzer pass, none of which this benchmark needs to exercise).
SCHEMA_TEXT = """DATABASE SCHEMA:
TABLE departments (id INTEGER, name TEXT, budget REAL)
TABLE employees (id INTEGER, name TEXT, department_id INTEGER, manager_id INTEGER, salary REAL, hire_date TEXT, email TEXT)
  FK: employees.department_id -> departments.id
  FK: employees.manager_id -> employees.id
TABLE customers (id INTEGER, name TEXT, email TEXT, phone TEXT, city TEXT, signup_date TEXT)
TABLE categories (id INTEGER, name TEXT)
TABLE products (id INTEGER, name TEXT, category_id INTEGER, price REAL, description TEXT, in_stock INTEGER)
  FK: products.category_id -> categories.id
TABLE orders (id INTEGER, customer_id INTEGER, sales_rep_id INTEGER, order_date TEXT, status TEXT)
  FK: orders.customer_id -> customers.id
  FK: orders.sales_rep_id -> employees.id
TABLE order_items (id INTEGER, order_id INTEGER, product_id INTEGER, quantity INTEGER, unit_price REAL)
  FK: order_items.order_id -> orders.id
  FK: order_items.product_id -> products.id
TABLE reviews (id INTEGER, product_id INTEGER, customer_id INTEGER, rating INTEGER, comment TEXT, review_date TEXT)
  FK: reviews.product_id -> products.id
  FK: reviews.customer_id -> customers.id

NOTES:
- order_items.unit_price is the price AT THE TIME of the order (may differ from products.price today).
- orders.status is one of: 'completed', 'pending', 'cancelled'.
- employees.manager_id is NULL for the one employee with no manager (the top of the org).
- employees.salary is NULL for one employee (a new hire whose pay isn't finalized yet).
- customers.phone is NULL for customers who signed up without providing one.
- products.description is NULL for a few products that have never been described.
- All dates are stored as 'YYYY-MM-DD' text.
"""


def build_fixture(path: Path = FIXTURE_PATH) -> Path:
    """(Re)builds the benchmark fixture database at `path` from scratch --
    deterministic, drops and recreates every time so re-running the
    benchmark never depends on leftover state from a previous run."""
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA_SQL)

    departments = [
        (1, "Sales", 500000.0),
        (2, "Engineering", 1200000.0),
        (3, "Marketing", 300000.0),
        (4, "Support", 250000.0),
    ]
    conn.executemany("INSERT INTO departments VALUES (?,?,?)", departments)

    # employees.manager_id: id 1 (Aisha) has NO manager (NULL) -- the top exec.
    # employees.salary: id 11 (Zoya) has NO recorded salary (NULL) -- a new
    # Marketing hire whose pay hasn't been finalized yet. This is the exact
    # real-world shape of the reported production bug ("Who has the highest
    # salary?" returning a NULL-salary row) -- see RANK-06/RANK-16/RANK-17/
    # WIN-03 in dataset.py, which specifically exercise ranking questions
    # over this column now that it can genuinely be NULL.
    employees = [
        (1, "Aisha Khan", 2, None, 220000.0, "2015-01-10", "aisha@company.com"),
        (2, "Ravi Mehta", 1, 1, 95000.0, "2018-03-15", "ravi@company.com"),
        (3, "Sara Ahmed", 1, 1, 88000.0, "2019-06-01", "sara@company.com"),
        (4, "Farhan Ali", 1, 1, 91000.0, "2020-02-20", "farhan@company.com"),
        (5, "Priya Nair", 2, 1, 130000.0, "2017-07-11", "priya@company.com"),
        (6, "Omar Siddiqui", 2, 5, 105000.0, "2021-09-01", "omar@company.com"),
        (7, "Neha Gupta", 3, 1, 78000.0, "2019-11-05", "neha@company.com"),
        (8, "Yusuf Khan", 4, 1, 62000.0, "2022-01-15", "yusuf@company.com"),
        (9, "Zara Sheikh", 4, 8, 58000.0, "2022-05-20", "zara@company.com"),
        (10, "Imran Qureshi", 1, 1, 99000.0, "2016-08-08", "imran@company.com"),
        (11, "Zoya Malik", 3, 7, None, "2024-04-01", "zoya@company.com"),
    ]
    conn.executemany("INSERT INTO employees VALUES (?,?,?,?,?,?,?)", employees)

    # customers.phone: several NULLs (2, 5, 9) for NULL-handling questions.
    customers = [
        (1, "Ahmed Raza", "ahmed.r@example.com", "9876543210", "Mumbai", "2023-01-05"),
        (2, "Fatima Noor", "fatima@example.com", None, "Delhi", "2023-02-14"),
        (3, "John Carter", "john.carter@example.com", "9123456780", "Karachi", "2023-03-01"),
        (4, "Layla Hassan", "layla@example.com", "9988776655", "Lahore", "2023-03-20"),
        (5, "Michael Chen", "michael@example.com", None, "Mumbai", "2023-04-11"),
        (6, "Sofia Rossi", "sofia@example.com", "9871234560", "Delhi", "2023-05-02"),
        (7, "David Kim", "david@example.com", "9012345678", "Karachi", "2023-05-30"),
        (8, "Emma Wilson", "emma@example.com", "9765432109", "Lahore", "2023-06-15"),
        (9, "Hassan Iqbal", "hassan@example.com", None, "Mumbai", "2023-07-01"),
        (10, "Grace Lee", "grace@example.com", "9345678901", "Delhi", "2023-07-19"),
        (11, "Bilal Ahmed", "bilal@example.com", "9456123789", "Karachi", "2023-08-02"),
        (12, "Olivia Brown", "olivia@example.com", "9567891234", "Lahore", "2023-08-25"),
    ]
    conn.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?)", customers)

    categories = [
        (1, "Electronics"), (2, "Clothing"), (3, "Home & Kitchen"), (4, "Books"), (5, "Sports"),
    ]
    conn.executemany("INSERT INTO categories VALUES (?,?)", categories)

    # products.description: NULL for ids 6, 13 (a few undocumented products).
    products = [
        (1, "Wireless Mouse", 1, 799.0, "Ergonomic wireless mouse with USB receiver", 1),
        (2, "Bluetooth Speaker", 1, 1999.0, "Portable speaker with 12-hour battery", 1),
        (3, "Laptop Stand", 1, 1299.0, "Adjustable aluminum laptop stand", 1),
        (4, "Cotton T-Shirt", 2, 499.0, "100% cotton crew neck t-shirt", 1),
        (5, "Denim Jacket", 2, 2499.0, "Classic blue denim jacket", 0),
        (6, "Running Shoes", 5, 3499.0, None, 1),
        (7, "Yoga Mat", 5, 899.0, "Non-slip yoga mat, 6mm thick", 1),
        (8, "Non-Stick Pan", 3, 1599.0, "12-inch non-stick frying pan", 1),
        (9, "Coffee Maker", 3, 4999.0, "Drip coffee maker, 12-cup capacity", 1),
        (10, "Novel: The Long Road", 4, 399.0, "Bestselling fiction novel", 1),
        (11, "Cookbook: Home Kitchen", 4, 599.0, "Recipes for everyday home cooking", 1),
        (12, "Desk Lamp", 3, 1099.0, "LED desk lamp with adjustable brightness", 1),
        (13, "Water Bottle", 5, 349.0, None, 1),
        (14, "Wireless Keyboard", 1, 1499.0, "Slim wireless keyboard", 0),
        (15, "Winter Scarf", 2, 599.0, "Wool blend winter scarf", 1),
    ]
    conn.executemany("INSERT INTO products VALUES (?,?,?,?,?,?)", products)

    # orders.status: mix of completed/pending/cancelled across a spread of dates
    # (2023-01 through 2024-03) so date-filtering questions have real cutoffs
    # to distinguish. sales_rep_id only set for reps in the Sales department.
    orders = [
        (1, 1, 2, "2023-02-01", "completed"),
        (2, 2, 2, "2023-02-15", "completed"),
        (3, 3, 3, "2023-03-05", "completed"),
        (4, 1, 2, "2023-03-20", "completed"),
        (5, 4, 4, "2023-04-02", "cancelled"),
        (6, 5, 3, "2023-04-18", "completed"),
        (7, 6, 10, "2023-05-10", "completed"),
        (8, 2, 2, "2023-05-25", "pending"),
        (9, 7, 4, "2023-06-01", "completed"),
        (10, 3, 3, "2023-06-14", "completed"),
        (11, 8, 10, "2023-07-02", "completed"),
        (12, 1, 2, "2023-07-20", "completed"),
        (13, 9, 4, "2023-08-05", "cancelled"),
        (14, 10, 3, "2023-08-22", "completed"),
        (15, 4, 4, "2023-09-01", "completed"),
        (16, 5, 3, "2023-09-15", "pending"),
        (17, 11, 2, "2023-10-02", "completed"),
        (18, 6, 10, "2023-10-20", "completed"),
        (19, 7, 4, "2023-11-05", "completed"),
        (20, 12, 2, "2023-11-25", "completed"),
        (21, 2, 2, "2023-12-10", "completed"),
        (22, 8, 10, "2024-01-05", "completed"),
        (23, 9, 4, "2024-01-20", "completed"),
        (24, 1, 2, "2024-02-02", "completed"),
        (25, 3, 3, "2024-02-18", "pending"),
        (26, 10, 3, "2024-03-01", "completed"),
    ]
    conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", orders)

    order_items = [
        (1, 1, 1, 2, 799.0), (2, 1, 4, 1, 499.0),
        (3, 2, 2, 1, 1999.0),
        (4, 3, 8, 1, 1599.0), (5, 3, 9, 1, 4999.0),
        (6, 4, 3, 1, 1299.0),
        (7, 5, 5, 1, 2499.0),
        (8, 6, 6, 2, 3499.0),
        (9, 7, 7, 3, 899.0),
        (10, 8, 1, 1, 799.0),
        (11, 9, 10, 2, 399.0), (12, 9, 11, 1, 599.0),
        (13, 10, 2, 1, 1999.0), (14, 10, 14, 1, 1499.0),
        (15, 11, 12, 1, 1099.0),
        (16, 12, 4, 3, 499.0),
        (17, 13, 6, 1, 3499.0),
        (18, 14, 9, 1, 4999.0),
        (19, 15, 15, 2, 599.0),
        (20, 16, 8, 1, 1599.0),
        (21, 17, 1, 1, 799.0), (22, 17, 2, 1, 1999.0),
        (23, 18, 6, 1, 3499.0),
        (24, 19, 10, 5, 399.0),
        (25, 20, 3, 2, 1299.0),
        (26, 21, 4, 2, 499.0),
        (27, 22, 6, 1, 3499.0),
        (28, 23, 11, 3, 599.0),
        (29, 24, 1, 1, 799.0),
        (30, 25, 9, 1, 4999.0),
        (31, 26, 7, 2, 899.0),
    ]
    conn.executemany("INSERT INTO order_items VALUES (?,?,?,?,?)", order_items)

    reviews = [
        (1, 1, 3, 5, "Great mouse, very responsive", "2023-02-10"),
        (2, 2, 6, 4, "Good sound quality", "2023-05-15"),
        (3, 6, 1, 5, "Best running shoes I have owned", "2023-04-25"),
        (4, 6, 8, 2, "Runs small, had to return", "2023-07-10"),
        (5, 9, 3, 5, "Makes great coffee every morning", "2023-06-20"),
        (6, 9, 9, 3, "Average, nothing special", "2023-08-10"),
        (7, 4, 2, 4, "Comfortable and fits well", "2023-02-20"),
        (8, 14, 10, 1, "Keys stopped working after a week", "2023-06-25"),
        (9, 7, 7, 5, "Perfect thickness for yoga", "2023-06-10"),
        (10, 3, 4, 4, "Sturdy and adjustable", "2023-03-25"),
    ]
    conn.executemany("INSERT INTO reviews VALUES (?,?,?,?,?,?)", reviews)

    conn.commit()
    conn.close()
    return path


if __name__ == "__main__":
    p = build_fixture()
    print(f"Fixture built at {p}")
