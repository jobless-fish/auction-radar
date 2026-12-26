-- 제목: 싸게 사기 좋은 요일
-- 질문: 품목마다 값이 싼 요일과 비싼 요일은, 차이가 얼마나 나나?
-- 답: 요일 차이가 가장 큰 품목은 {품목}, 싼 {싼요일}요일과 비싼 {비싼요일}요일의 차이 {차이}%p
-- 쓴 것: 가운데 이동평균으로 추세 빼기, 조건부 집계(피벗), 순위
-- 까닭: 값이 오르는 철에는 뒤쪽 요일이 비싸 보이므로, 앞뒤 3번(7번) 평균으로 나눈 비율을 비교했다. 요일마다 6번 이상 거래되고 금액이 50억 원을 넘는 품목만 본다. 두 달 남짓한 자료라 참고용이다. 요일 칸은 평소를 100으로 본 값이다.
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
    WHERE share >= 0.5
),
daily AS (
    SELECT d.trd_date, d.lclsf_nm, d.mclsf_nm, SUM(d.amount) / SUM(d.base) AS price, SUM(d.amount) AS amount
    FROM daily_items d
    JOIN pick p ON p.trd_date = d.trd_date AND p.src = d.src AND p.rk = 1
    WHERE d.basis = 'kg' AND d.mclsf_nm NOT LIKE '기타%'
    GROUP BY d.trd_date, d.lclsf_nm, d.mclsf_nm
    HAVING SUM(d.n) >= 30
),
ratio AS (              -- 그날 값 ÷ 앞뒤 3번을 합친 평균 = 추세를 뺀 비싼 정도
    SELECT lclsf_nm, mclsf_nm, amount, CAST(strftime('%w', trd_date) AS INTEGER) AS dow,
           price / AVG(price) OVER around AS r, COUNT(*) OVER around AS near
    FROM daily
    WINDOW around AS (PARTITION BY lclsf_nm, mclsf_nm ORDER BY trd_date
                      ROWS BETWEEN 3 PRECEDING AND 3 FOLLOWING)
),
by_dow AS (
    SELECT lclsf_nm, mclsf_nm, dow, AVG(r) AS r, COUNT(*) AS days, SUM(amount) AS amount,
           ROW_NUMBER() OVER (PARTITION BY lclsf_nm, mclsf_nm ORDER BY AVG(r)) AS cheap,
           ROW_NUMBER() OVER (PARTITION BY lclsf_nm, mclsf_nm ORDER BY AVG(r) DESC) AS dear
    FROM ratio
    WHERE near = 7 AND dow <> 0
    GROUP BY lclsf_nm, mclsf_nm, dow
    HAVING COUNT(*) >= 6
)
SELECT mclsf_nm AS 품목, lclsf_nm AS 분류,
       MAX(CASE WHEN cheap = 1 THEN substr('일월화수목금토', dow + 1, 1) END) AS 싼요일,
       MAX(CASE WHEN dear = 1 THEN substr('일월화수목금토', dow + 1, 1) END) AS 비싼요일,
       ROUND((MAX(r) - MIN(r)) * 100, 1) AS 차이,
       ROUND(MAX(CASE WHEN dow = 1 THEN r END) * 100, 1) AS 월,
       ROUND(MAX(CASE WHEN dow = 2 THEN r END) * 100, 1) AS 화,
       ROUND(MAX(CASE WHEN dow = 3 THEN r END) * 100, 1) AS 수,
       ROUND(MAX(CASE WHEN dow = 4 THEN r END) * 100, 1) AS 목,
       ROUND(MAX(CASE WHEN dow = 5 THEN r END) * 100, 1) AS 금,
       ROUND(MAX(CASE WHEN dow = 6 THEN r END) * 100, 1) AS 토
FROM by_dow
GROUP BY lclsf_nm, mclsf_nm
HAVING COUNT(*) >= 5 AND SUM(amount) >= 5000000000
ORDER BY MAX(r) - MIN(r) DESC
LIMIT 15;
