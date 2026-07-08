import sqlite3

conn = sqlite3.connect("shoe_shop.db")
cursor = conn.cursor()

cursor.executescript("""
PRAGMA foreign_keys = ON;

DROP TABLE IF EXISTS order_items;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS customers;
DROP TABLE IF EXISTS products;
DROP TABLE IF EXISTS categories;

CREATE TABLE categories (
    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
    category_name TEXT NOT NULL
);

CREATE TABLE products (
    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_name TEXT NOT NULL,
    brand TEXT,
    category_id INTEGER,
    price REAL,
    stock INTEGER,
    FOREIGN KEY(category_id) REFERENCES categories(category_id)
);

CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_name TEXT NOT NULL,
    phone TEXT,
    city TEXT
);

CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER,
    order_date TEXT,
    total_amount REAL,
    FOREIGN KEY(customer_id) REFERENCES customers(customer_id)
);

CREATE TABLE order_items (
    order_item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER,
    product_id INTEGER,
    quantity INTEGER,
    price REAL,
    FOREIGN KEY(order_id) REFERENCES orders(order_id),
    FOREIGN KEY(product_id) REFERENCES products(product_id)
);

INSERT INTO categories(category_name) VALUES
('Running'),
('Casual'),
('Formal');

INSERT INTO products(product_name,brand,category_id,price,stock) VALUES
('Nike Air Max','Nike',1,499,20),
('Adidas Ultraboost','Adidas',1,599,15),
('Puma RS-X','Puma',2,399,18),
('Bata Leather Shoe','Bata',3,299,30),
('Converse Classic','Converse',2,350,25);

INSERT INTO customers(customer_name,phone,city) VALUES
('Ahmed Ali','0501111111','Riyadh'),
('Sara Khan','0502222222','Jeddah'),
('Mohammed Hassan','0503333333','Dammam');

INSERT INTO orders(customer_id,order_date,total_amount) VALUES
(1,'2026-07-01',998),
(2,'2026-07-02',399),
(3,'2026-07-03',649);

INSERT INTO order_items(order_id,product_id,quantity,price) VALUES
(1,1,2,499),
(2,3,1,399),
(3,4,1,299),
(3,5,1,350);
""")

conn.commit()

print("✅ Database created successfully!")

print("\nTables:")
cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
for table in cursor.fetchall():
    print("-", table[0])

print("\nProducts:")
cursor.execute("SELECT product_name, price, stock FROM products;")
for row in cursor.fetchall():
    print(row)

conn.close()