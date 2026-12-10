-- "What was our revenue in March from orders that included a mug?"
SELECT SUM(o.amount) AS revenue
FROM orders o
JOIN order_items i ON i.order_id = o.id
WHERE i.sku LIKE 'MUG%'
  AND o.created_at >= '2025-03-01' AND o.created_at < '2025-04-01';
