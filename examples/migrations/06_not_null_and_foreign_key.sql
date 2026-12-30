ALTER TABLE invoices
    ALTER COLUMN status SET NOT NULL,
    ADD CONSTRAINT invoices_organization_id_fkey
        FOREIGN KEY (organization_id) REFERENCES organizations (id);
