CREATE INDEX IF NOT EXISTS ix_awb_bgd_table_group
    ON cv.awb_bgd ((COALESCE(TRIM(awb_number), '')), (COALESCE(TRIM(hawb_number), '')),
                  (CASE WHEN TRIM(awb_number) <> '' AND TRIM(hawb_number) <> '' THEN 0 ELSE id END));
CREATE INDEX IF NOT EXISTS ix_awb_cas_table_group
    ON cv.awb_cas ((COALESCE(TRIM(awb_number), '')), (COALESCE(TRIM(hawb_number), '')),
                  (CASE WHEN TRIM(awb_number) <> '' AND TRIM(hawb_number) <> '' THEN 0 ELSE id END));
