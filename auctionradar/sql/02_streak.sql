-- 제목: 며칠째 오르거나 내리는 품목
-- 질문: 쉬지 않고 계속 오르거나 내리는 품목은, 며칠째이고 얼마나 움직였나?
-- 답: 가장 오래 이어진 품목은 {품목}, {일수}거래일째 {방향} ({누적}%)
-- 쓴 것: 연속 구간 찾기(gaps and islands), LAG, 누적 합
-- 까닭: 방향이 바뀔 때마다 1을 더해 가면 같은 방향이 이어지는 동안 번호가 같다. 그 번호로 묶으면 반복문 없이 연속 구간이 나온다.
WITH fill AS (
    SELECT trd_date, src, SUM(n) * 1.0 / AVG(SUM(n)) OVER (PARTITION BY src) AS share
    FROM daily_items
    WHERE trd_date BETWEEN :start AND :day
    GROUP BY trd_date, src
),
pick AS (
    SELECT trd_date, src,
           ROW_NUMBER() OVER (PARTITION BY trd_date ORDER BY share DESC, src DESC) AS rk
    FROM fill
),
daily AS (
    SELECT d.trd_date, d.lclsf_nm, d.mclsf_nm, SUM(d.amount) / SUM(d.base) AS price, SUM(d.n) AS n
    FROM daily_items d
    JOIN pick p ON p.trd_date = d.trd_date AND p.src = d.src AND p.rk = 1
    WHERE d.basis = 'kg' AND d.mclsf_nm NOT LIKE '기타%'
    GROUP BY d.trd_date, d.lclsf_nm, d.mclsf_nm
    HAVING SUM(d.n) >= 30
),
move AS (               -- 하루 움직임의 방향: 1 오름, -1 내림, 0 그대로
    SELECT *, LAG(price) OVER w AS prev,
           CASE WHEN price > LAG(price) OVER w THEN 1 WHEN price < LAG(price) OVER w THEN -1 ELSE 0 END AS dir
    FROM daily
    WINDOW w AS (PARTITION BY lclsf_nm, mclsf_nm ORDER BY trd_date)
),
turn AS (               -- 방향이 바뀐 자리만 1
    SELECT *, CASE WHEN dir = LAG(dir) OVER (PARTITION BY lclsf_nm, mclsf_nm ORDER BY trd_date) THEN 0 ELSE 1 END AS changed
    FROM move
    WHERE prev IS NOT NULL
),
island AS (             -- 바뀐 횟수를 누적하면 이어진 구간마다 번호가 하나씩 붙는다
    SELECT *, SUM(changed) OVER (PARTITION BY lclsf_nm, mclsf_nm ORDER BY trd_date) AS grp
    FROM turn
),
runs AS (
    SELECT lclsf_nm, mclsf_nm, grp, dir, COUNT(*) AS days, MIN(trd_date) AS since, MAX(trd_date) AS until
    FROM island
    GROUP BY lclsf_nm, mclsf_nm, grp, dir
)
SELECT r.mclsf_nm AS 품목, r.lclsf_nm AS 분류,
       CASE r.dir WHEN 1 THEN '오름' ELSE '내림' END AS 방향, r.days AS 일수, r.since AS 시작,
       ROUND(a.prev) AS 시작전값, ROUND(b.price) AS 값,
       ROUND((b.price / a.prev - 1) * 100, 1) AS 누적
FROM runs r
JOIN move a ON a.lclsf_nm = r.lclsf_nm AND a.mclsf_nm = r.mclsf_nm AND a.trd_date = r.since
JOIN move b ON b.lclsf_nm = r.lclsf_nm AND b.mclsf_nm = r.mclsf_nm AND b.trd_date = r.until
WHERE r.until = :day AND r.dir <> 0 AND r.days >= 3
ORDER BY r.days DESC, ABS(b.price / a.prev - 1) DESC
LIMIT 15;
