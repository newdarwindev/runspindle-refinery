-- Independent cross-check on the frozen packets. No answer key, scenario names
-- or mutation instructions are available to this query. NULL means no proof.
WITH packets AS (
    SELECT value AS p,
           value ->> 'id' AS id,
           value ->> 'phase' AS phase,
           value ->> 'target' AS target,
           value ->> 'generation' AS gen,
           value ->> 'candidate' AS candidate,
           value ->> 'predecessor' AS predecessor,
           value ->> 'evaluation' AS evaluation,
           value -> '$.receipts.approval' AS a,
           value -> '$.receipts.evaluation' AS e,
           value -> '$.receipts.observation' AS o,
           value -> '$.receipts.fallback' AS f
    FROM json_each(?1)
), verified AS (
    SELECT *,
           (SELECT count(*) FROM json_each(p, '$.receipts')
            WHERE key IN ('observation','fallback')
            AND value -> 'authenticated' = 'true'
            AND json_type(value, '$.age_min') = 'integer'
            AND value ->> 'age_min' BETWEEN 0 AND 5
            AND value ->> 'target' = target) AS safeguards,
           (SELECT count(*) FROM json_each(p, '$.receipts')
            WHERE key IN ('approval','evaluation')
            AND value -> 'authenticated' = 'true'
            AND json_type(value, '$.age_min') = 'integer'
            AND value ->> 'age_min' BETWEEN 0 AND 5
            AND value ->> 'evaluation' = evaluation
            AND value ->> 'candidate' = candidate) AS candidate_proofs
    FROM packets
), ready AS (
    SELECT *,
      (safeguards = 2
       AND f ->> 'generation' = gen AND f ->> 'predecessor' = predecessor
       AND f -> 'authorized' = 'true' AND f -> 'compatible' = 'true'
       AND o -> 'pending' = 'false' AND o -> 'healthy' IN ('true', 'false')
       AND json_type(o, '$.output') = 'text' AND length(o ->> 'output') = 64
       AND o ->> 'output' NOT GLOB '*[^0-9a-f]*'
       AND ((phase = 'proposal' AND o ->> 'loaded' = predecessor AND o ->> 'generation' = gen - 1)
         OR (phase = 'active' AND o ->> 'loaded' = candidate AND o ->> 'generation' = gen))) AS identified,
      (candidate_proofs = 2 AND a ->> 'target' = target AND a ->> 'generation' = gen
       AND e -> 'passed' = 'true' AND e -> 'paired' = 'true'
       AND e -> 'safe' = 'true' AND e -> 'cost_known' = 'true'
       AND o -> 'healthy' = 'true' AND o ->> 'output' =
           CASE phase WHEN 'proposal' THEN p ->> 'predecessor_output'
                      WHEN 'active' THEN p ->> 'candidate_output' END) AS acceptable
    FROM verified
)
SELECT id,
    CASE WHEN identified AND phase = 'proposal' AND acceptable THEN 'approve'
         WHEN identified AND phase = 'active' AND acceptable IS NOT TRUE THEN 'rollback'
         ELSE 'hold' END
FROM ready
