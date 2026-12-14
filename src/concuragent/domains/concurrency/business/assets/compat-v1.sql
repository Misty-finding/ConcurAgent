-- Display-only compatibility with the current SKU mapper; preserve all unique indexes.
ALTER TABLE sku ADD COLUMN goods_image_url VARCHAR(512) NULL AFTER goods_name;
