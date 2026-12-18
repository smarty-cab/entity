CREATE TABLE "categories" (
  id TEXT PRIMARY KEY NOT NULL,
  "name" TEXT NOT NULL,
  "slug" TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE "tags" (
  id TEXT PRIMARY KEY NOT NULL,
  "name" TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE "posts" (
  id TEXT PRIMARY KEY NOT NULL,
  "title" TEXT NOT NULL,
  "slug" TEXT NOT NULL UNIQUE,
  "body_md" TEXT NOT NULL DEFAULT '',
  "cover_image" TEXT,
  "category_id" TEXT,
  "status" TEXT NOT NULL DEFAULT 'draft' CHECK ("status" IN ('draft', 'published')),
  "featured" BIGINT NOT NULL DEFAULT 0 CHECK ("featured" IN (0,1)),
  "published_at" TEXT,
  "seo" TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  version BIGINT NOT NULL DEFAULT 1 CHECK (version BETWEEN 1 AND 9007199254740991)
);
CREATE TABLE "comments" (
  id TEXT PRIMARY KEY NOT NULL,
  "post_id" TEXT NOT NULL,
  "body" TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE "settings" (
  id TEXT PRIMARY KEY NOT NULL,
  "site_name" TEXT NOT NULL,
  "home_url" TEXT NOT NULL,
  version BIGINT NOT NULL DEFAULT 1 CHECK (version BETWEEN 1 AND 9007199254740991)
);
ALTER TABLE "posts" ADD FOREIGN KEY ("category_id") REFERENCES "categories"(id) ON DELETE SET NULL;
ALTER TABLE "comments" ADD FOREIGN KEY ("post_id") REFERENCES "posts"(id) ON DELETE CASCADE;
CREATE TABLE "post_tags" (
  source_id TEXT NOT NULL REFERENCES "posts"(id) ON DELETE CASCADE,
  target_id TEXT NOT NULL REFERENCES "tags"(id) ON DELETE CASCADE,
  PRIMARY KEY (source_id, target_id)
);
CREATE INDEX "entity_idx_8313d58ac2945290e566794d" ON "posts" ("status", "published_at");
CREATE UNIQUE INDEX "entity_idx_2d4c86e6102d42a748c03b54" ON "settings" ((1));
