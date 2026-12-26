-- 제목: 두 출처 맞춰 보기
-- 질문: 같은 날 같은 품목인데 실시간 낙찰과 정산 값이 크게 다른 것은?
-- 답: 차이가 가장 큰 것은 {날짜} {품목}, 낙찰 {낙찰값}원과 정산 {정산값}원/kg ({차이}%)
-- 쓴 것: 조건부 집계로 두 출처를 한 줄에 놓기, 비교할 날 고르기(EXISTS)
-- 까닭: 출처마다 표를 만들어 조인하면 같은 표를 두 번 읽는다. CASE로 한 번에 읽어 옆으로 펼쳤다. 두 출처가 다 있는 날만 골라, 한쪽이 아직 안 들어온 날을 차이로 잘못 세지 않는다. 물량비율이 100에서 멀면 값이 달라서가 아니라 한쪽이 덜 모인 탓일 수 있다.
WITH side AS (
    SELECT d.trd_date, d.lclsf_nm, d.mclsf_nm,
           SUM(CASE WHEN d.src = 'rt' THEN d.amount END)     AS rt_won,
           SUM(CASE WHEN d.src = 'rt' THEN d.base END)       AS rt_kg,
           SUM(CASE WHEN d.src = 'rt' THEN d.n END)          AS rt_n,
           SUM(CASE WHEN d.src = 'settle' THEN d.amount END) AS st_won,
           SUM(CASE WHEN d.src = 'settle' THEN d.base END)   AS st_kg
    FROM daily_items d
    WHERE d.basis = 'kg' AND d.mclsf_nm NOT LIKE '기타%' AND d.trd_date BETWEEN date(:day, '-9 days') AND :day
      AND EXISTS (SELECT 1 FROM daily_items x WHERE x.trd_date = d.trd_date AND x.src = 'rt')
      AND EXISTS (SELECT 1 FROM daily_items x WHERE x.trd_date = d.trd_date AND x.src = 'settle')
    GROUP BY d.trd_date, d.lclsf_nm, d.mclsf_nm
)
SELECT trd_date AS 날짜, mclsf_nm AS 품목, lclsf_nm AS 분류,
       ROUND(rt_won / rt_kg) AS 낙찰값, ROUND(st_won / st_kg) AS 정산값,
       ROUND((st_won / st_kg) / (rt_won / rt_kg) * 100 - 100, 1) AS 차이,
       ROUND(st_kg / rt_kg * 100) AS 물량비율, rt_n AS 낙찰건수
FROM side
WHERE rt_n >= 100 AND st_kg > 0 AND rt_kg > 0
ORDER BY ABS((st_won / st_kg) / (rt_won / rt_kg) - 1) DESC
LIMIT 15;
