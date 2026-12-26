-- 제목: 시장마다 경매가 끝나는 시각
-- 질문: 하루 물량의 절반과 90%가 팔리는 시각은 시장마다 몇 시인가?
-- 답: 물량의 90%가 가장 일찍 팔리는 시장은 {시장}, {구할}
-- 쓴 것: 누적 합으로 백분위 시각 찾기, 시각 단위로 먼저 줄이기
-- 까닭: 낙찰을 한 건씩 누적하지 않고 5분 칸으로 먼저 묶어 창 함수가 다루는 행을 크게 줄였다. 경매가 전날 밤에 시작하므로 시각은 날짜까지 함께 본다.
WITH slot AS (          -- 시장 × 5분
    SELECT market_nm, scsbd_at / 300 * 300 AS at5, SUM(qty * unit_qty) AS kg, COUNT(*) AS n
    FROM trades
    WHERE trd_date = :day AND unit_nm = 'kg' AND scsbd_at IS NOT NULL AND qty > 0 AND unit_qty > 0
    GROUP BY market_nm, scsbd_at / 300 * 300
),
cum AS (
    SELECT *,
           SUM(kg) OVER (PARTITION BY market_nm ORDER BY at5 ROWS UNBOUNDED PRECEDING) * 1.0
             / SUM(kg) OVER (PARTITION BY market_nm) AS upto
    FROM slot
)
SELECT market_nm AS 시장,
       strftime('%m-%d %H:%M', MIN(at5), 'unixepoch', '+9 hours') AS 시작,
       strftime('%m-%d %H:%M', MIN(CASE WHEN upto >= 0.5 THEN at5 END), 'unixepoch', '+9 hours') AS 절반,
       strftime('%m-%d %H:%M', MIN(CASE WHEN upto >= 0.9 THEN at5 END), 'unixepoch', '+9 hours') AS 구할,
       ROUND(SUM(kg) / 1000) AS 물량톤, SUM(n) AS 낙찰
FROM cum
GROUP BY market_nm
HAVING SUM(n) >= 100
ORDER BY MIN(CASE WHEN upto >= 0.9 THEN at5 END)
LIMIT 40;
