-- Links 1..N photos in order to a single intake_job (e.g. front label + back/inside view of the same box).
CREATE TABLE intake_job_photos (
    job_id     integer NOT NULL REFERENCES intake_jobs(id) ON DELETE CASCADE,
    photo_id   integer NOT NULL REFERENCES photos(id),
    position   integer NOT NULL DEFAULT 0,
    PRIMARY KEY (job_id, photo_id)
);
CREATE INDEX intake_job_photos_job ON intake_job_photos (job_id, position);

INSERT INTO intake_job_photos (job_id, photo_id, position)
SELECT id, photo_id, 0 FROM intake_jobs
ON CONFLICT DO NOTHING;
