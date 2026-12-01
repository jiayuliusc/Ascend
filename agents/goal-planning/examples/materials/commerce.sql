-- Synthetic practice fixture. No external service or database is required.
CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name TEXT, region TEXT);
CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER, amount INTEGER, status TEXT);
INSERT INTO customers VALUES (1,'Avery','North'),(2,'Blair','South'),(3,'Casey','East'),(4,'Drew','North');
INSERT INTO orders VALUES (1,1,120,'paid'),(2,1,80,'paid'),(3,2,50,'pending'),(4,4,200,'paid'),(5,4,10,'pending');
