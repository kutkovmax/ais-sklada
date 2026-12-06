ALTER TABLE materials
    ADD COLUMN min_stock numeric(18,3) NOT NULL DEFAULT 0,
    ADD CONSTRAINT materials_min_stock_check CHECK (min_stock >= 0 AND min_stock <> 'NaN'::numeric);
