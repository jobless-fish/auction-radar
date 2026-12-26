-- 제목: 돈이 몰리는 품목 (ABC 분석)
-- 질문: 최근 30일 거래 금액의 80%를 몇 개 품목이 차지하나?
-- 답: 전체 {전체품목수}품목 가운데 {A품목수}개가 금액의 80%를 차지 (1위 {품목} {비중}%)
-- 쓴 것: 누적 합 창 함수, 전체 대비 비중, 등급 나누기
-- 까닭: 누적 비중에서 자기 몫을 뺀 값으로 등급을 정해, 80% 선을 넘기는 바로 그 품목까지 A에 들어가게 했다.
WITH item AS (
    SELECT lclsf_nm, mclsf_nm, SUM(amount) AS won, SUM(base) AS kg, COUNT(DISTINCT trd_date) AS days
    FROM daily_items
    WHERE src = 'settle' AND basis = 'kg' AND trd_date BETWEEN date(:day, '-29 days') AND :day
    GROUP BY lclsf_nm, mclsf_nm
),
cum AS (
    SELECT *,
           won / SUM(won) OVER () AS share,
           SUM(won) OVER (ORDER BY won DESC ROWS UNBOUNDED PRECEDING) / SUM(won) OVER () AS upto,
           ROW_NUMBER() OVER (ORDER BY won DESC) AS rk
    FROM item
)
SELECT rk AS 순위, mclsf_nm AS 품목, lclsf_nm AS 분류,
       ROUND(won / 1e8, 1) AS 금액억원, ROUND(kg / 1000) AS 물량톤,
       ROUND(share * 100, 1) AS 비중, ROUND(upto * 100, 1) AS 누적비중,
       CASE WHEN upto - share < 0.80 THEN 'A' WHEN upto - share < 0.95 THEN 'B' ELSE 'C' END AS 등급,
       SUM(CASE WHEN upto - share < 0.80 THEN 1 ELSE 0 END) OVER () AS A품목수,
       COUNT(*) OVER () AS 전체품목수
FROM cum
ORDER BY rk
LIMIT 20;
