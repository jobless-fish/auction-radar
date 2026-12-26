-- 제목: 같은 물건, 시장마다 다른 값
-- 질문: 품종·등급이 같은 물건을 어느 도매시장이 싸게 팔고, 전국 평균과 얼마나 다른가?
-- 답: 전국 평균보다 가장 싼 시장은 {시장}, 같은 품종·등급 기준 {전국대비}%
-- 쓴 것: 같은 것끼리 짝지어 비교(표준화), 창 함수로 전국 합계, 순위
-- 까닭: 시장 평균값끼리 견주면 좋은 등급을 많이 파는 시장이 비싸 보인다. 날짜·품종·등급이 같은 칸마다 전국 값을 구하고, 그 값대로 팔았다면 얼마였을지와 실제 금액을 나눠 비교했다.
WITH cell AS (          -- 날짜 × 품종 × 등급 × 시장
    SELECT trd_date, sclsf_cd, mclsf_cd, lclsf_cd, grd_nm, market_nm,
           SUM(totprc) AS won, SUM(unit_tot_qty) AS kg
    FROM settlements
    WHERE trd_date BETWEEN date(:day, '-6 days') AND :day
      AND unit_nm = 'kg' AND totprc > 0 AND unit_tot_qty > 0
      AND grd_nm IS NOT NULL AND grd_nm <> '' AND sclsf_nm NOT LIKE '기타%'
    GROUP BY trd_date, lclsf_cd, mclsf_cd, sclsf_cd, grd_nm, market_nm
),
nation AS (
    SELECT *, SUM(won) OVER same / SUM(kg) OVER same AS ref, COUNT(*) OVER same AS markets
    FROM cell
    WINDOW same AS (PARTITION BY trd_date, lclsf_cd, mclsf_cd, sclsf_cd, grd_nm)
),
fair AS (               -- 5곳 넘게 판 물건만, 전국 값의 1/3~3배를 벗어난 칸은 입력 실수로 보고 뺀다
    SELECT market_nm, SUM(won) AS won, SUM(kg * ref) AS expected, SUM(kg) AS kg, COUNT(*) AS cells
    FROM nation
    WHERE markets >= 5 AND won / kg BETWEEN ref / 3 AND ref * 3
    GROUP BY market_nm
    HAVING COUNT(*) >= 100
)
SELECT RANK() OVER (ORDER BY won / expected) AS 순위, market_nm AS 시장,
       ROUND((won / expected - 1) * 100, 1) AS 전국대비,
       cells AS 비교한칸, ROUND(kg / 1000) AS 물량톤, ROUND(won / 1e8, 1) AS 금액억원
FROM fair
ORDER BY 순위
LIMIT 40;
