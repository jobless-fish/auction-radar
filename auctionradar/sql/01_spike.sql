-- 제목: 평소보다 크게 오른 품목
-- 질문: 오늘 값이 직전 7거래일 평균보다 가장 많이 오른 품목은?
-- 답: 가장 크게 오른 품목은 {품목}, 평소보다 {변화율}% ({평소}원 → {값}원/kg)
-- 쓴 것: 이동평균 창(ROWS BETWEEN), LAG, ROW_NUMBER
-- 까닭: 오늘 값을 평균에 넣으면 급등이 묻히므로 창을 '7행 전부터 1행 전까지'로 잡았다. 달력 7일이 아니라 거래된 7번을 세려고 RANGE가 아닌 ROWS를 썼다.
WITH fill AS (          -- 날짜·출처마다 평소 대비 얼마나 모였나
    SELECT trd_date, src, SUM(n) * 1.0 / AVG(SUM(n)) OVER (PARTITION BY src) AS share
    FROM daily_items
    WHERE trd_date BETWEEN :start AND :day
    GROUP BY trd_date, src
),
pick AS (               -- 하루에 출처 하나만: 더 많이 모인 쪽, 같으면 정산
    SELECT trd_date, src,
           ROW_NUMBER() OVER (PARTITION BY trd_date ORDER BY share DESC, src DESC) AS rk
    FROM fill
),
daily AS (              -- 품목 하루 값 = 금액 합 ÷ 무게 합 (단순 평균이 아니라 물량 가중)
    SELECT d.trd_date, d.lclsf_nm, d.mclsf_nm, SUM(d.amount) / SUM(d.base) AS price, SUM(d.n) AS n
    FROM daily_items d
    JOIN pick p ON p.trd_date = d.trd_date AND p.src = d.src AND p.rk = 1
    WHERE d.basis = 'kg' AND d.mclsf_nm NOT LIKE '기타%'
    GROUP BY d.trd_date, d.lclsf_nm, d.mclsf_nm
    HAVING SUM(d.n) >= 10   -- 몇 건뿐인 날의 값은 평소로 치지 않는다
),
win AS (
    SELECT *,
           AVG(price)  OVER last7 AS usual,
           COUNT(*)    OVER last7 AS days,
           LAG(price)  OVER (PARTITION BY lclsf_nm, mclsf_nm ORDER BY trd_date) AS prev
    FROM daily
    WINDOW last7 AS (PARTITION BY lclsf_nm, mclsf_nm ORDER BY trd_date
                     ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING)
)
SELECT mclsf_nm AS 품목, lclsf_nm AS 분류,
       ROUND(price) AS 값, ROUND(usual) AS 평소,
       ROUND((price / usual - 1) * 100, 1) AS 변화율,
       ROUND((price / prev - 1) * 100, 1) AS 전날대비,
       n AS 거래
FROM win
WHERE trd_date = :day AND days = 7 AND n >= 30
ORDER BY price / usual DESC
LIMIT 15;
