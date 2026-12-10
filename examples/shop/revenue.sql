-- Revenue per country for orders that contain at least one 'MUG' item
SELECT
    c.country,
    SUM(o.amount) AS revenue
FROM orders o
JOIN customers c ON c.id = o.customer_id
JOIN order_items i ON i.order_id = o.id
WHERE i.sku LIKE 'MUG%'
GROUP BY c.country;
