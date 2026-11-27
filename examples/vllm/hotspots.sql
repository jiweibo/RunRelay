SELECT category, name, COUNT(*) AS calls,
       ROUND(SUM(dur) / 1e6, 2) AS sum_ms,
       ROUND(MAX(dur) / 1e6, 2) AS max_ms
FROM slice
WHERE dur > 0 AND category IN ('kernel', 'gpu_memcpy', 'gpu_memset', 'cpu_op')
GROUP BY category, name
ORDER BY sum_ms DESC
LIMIT 20;
