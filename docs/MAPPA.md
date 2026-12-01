# Mappa del progetto sul PC (ingestion e indice)

Ricopiata dalla risposta di Copilot del 1-12 (cartella `ingestion_v2` sul PC). Serve a Claude per
riscrivere il codice qui: dice cosa fa ogni file e con quali nomi. Niente valori veri.

## 1. Il flusso, dall'inizio alla fine

| Passo | Cosa succede | File e funzione |
|---|---|---|
| 1 | Legge la configurazione e crea i servizi AWS del giro | `cli.py` `main` → `runtime.py` `aws_run_factory` |
| 2 | Elenca gli oggetti sorgente; tipo e identità dai metadati del percorso | `batch.py` `Run.list_sources`, `classify_key` |
| 3 | Pianifica i documenti; salta quelli già fatti, risolve revisioni e duplicati | `batch.py` `Run.plan`, `Run._skip_reason` |
| 4 | Legge i byte dalla sorgente e li dà ai worker | `aws_adapters.py` `S3SourceBucket.read`; `batch.py` `Run.execute`, `run_job` |
| 5 | Identifica il tipo, legge pagine e testo, estrae i dati, fa gli artefatti | `documents.py` `build_artifacts`; `pipeline.py` `process_file`; `extractors/`, `readers/` |
| 6 | Verifica le prove dei dati estratti; dove previsto confronta letture indipendenti | `verify/evidence.py` `verify_evidence`; `verify/cross_read.py` `compare` |
| 7 | Salva record JSON, Markdown e nota di completamento nell'archivio | `batch.py` `Run.write`; `aws_adapters.py` `S3ObjectStore` |
| 8 | Raccoglie i record validi e li trasforma in voci dell'indice | `batch.py` `publish_knowledge`; `knowledge/run.py` `publish_run_index`; `knowledge/ingestion.py` `read_ingestion_records` |
| 9 | Costruisce i file dell'indice (civile o EJ200) e il rapporto | `knowledge/build.py` `build_index`; `knowledge/report.py` `IndexReport` |
| 10 | Pubblica una versione e sposta il puntatore; report del giro e notifica | `knowledge/publish.py` `publish_index`; `batch.py` `run`, `notify_report` |

Il comando separato `publish` pubblica snapshot dei record estratti, con correzioni e controlli:
non è il passo che costruisce l'indice `knowledge`.

## 2. File e funzioni pubbliche

### `src/ingestion/`

| File | Cosa fa |
|---|---|
| `aws_adapters.py` | Adattatori S3. `S3SourceBucket.list(prefix)`, `.read(key, version_id)`. `S3ObjectStore.get`, `.put`, `.put_if_absent`, `.put_if_match`, `.list`, `.delete`. |
| `batch.py` | Configurazione e regia del giro. `RunConfig.from_env(program, environ)`; `model_tags(config)`; `classify_key(info, program)`, `origin_key(key)`, `document_identity(name)`, `source_subpath(document)`, `type_folder(kind)`; `run_job(job, backend)`; `Run` con `acquire`, `release`, `list_sources`, `plan`, `write`, `execute`; `knowledge_bundles(outcomes)`, `publish_knowledge(store, program, outcomes, run_id, report_key)`, `render_report(report)`, `new_run_id(now)`, `run(config, factory, run_id, ledger_dir)`, `run_notification(report, report_key)`, `notify_report(notifier, report, report_key)`, `summary(report)`. Tipi: `RunConfig`, `OutputStore`, `RunServices`, `SourceDocument`, `DocumentOutcome`, `RunReport`, `Job`, `JobResult`, `RunLocked`. |
| `cli.py` | CLI di ingestion e snapshot. `Services`; `main(argv, factory, environ, stdout, run_factory)` → codice di uscita. |
| `config.py` | `Settings.from_env(environ)`: impostazioni validate del singolo percorso. |
| `document_markdown.py` | Markdown di testo, sezioni e tabelle. `page_ranges(numbers)`, `document_from_pages(title, pages, page_markdown)`, `render_document_markdown(document)`. Modelli `MarkdownBlock`, `MarkdownSection`, `MarkdownDocument`. |
| `documents.py` | Coordina letture ed estrazioni per tipo. `bedrock_backend(...)`, `visual_prompt(kind, name)`, `model_tag(kind, backend)`, `table_rows_text(layer)`, `rdr_scan_decision_pages(lines_by_page)`, `repair_version(issue)`, `procedure_markdown(name, data)`, `markdown_pages(record_pages, data)`, `build_artifacts(document, backend)`, `markdown_artifacts(kind, name, data, record, reasons)`, `load_record(kind, data)`, `verified_assets(markdown, asset_exists)`, `markdown_status(artifacts)`, `outcome_reasons(artifacts)`, `artifact_statuses(artifacts)`. Tipi `RepairRecord`, `DocumentInput`, `DocumentArtifacts`, `ModelBackend`, `ConversionRequired`. |
| `identify.py` | `dr_qualifiers_valid(qualifiers, suffix)` → bool; `identify(key, data, settings, source_version_id, source_etag)` → riferimento al documento o rifiuto motivato. |
| `llm.py` | Client del modello: retry, schema, spesa. `call_context(...)`, `call_context_fields()`, `ModelSettings.from_env(environ)`, `classify_error(exc)`, `ledger_totals(path, run_id)`, `ModelClient.from_settings(settings)`, `.call_text(request)`, `.call_json(request, schema)`. Errori `ModelSettingsError`, `ModelTemporaryError`, `ModelPermanentError`, `ModelSchemaError`; dati `ModelText`, `ModelImage`, `ModelMessage`, `ModelRequest`, `ModelUsage`, `ModelResult`, `LedgerTotals`; protocollo `ModelRuntime`. |
| `models.py` | Contratti condivisi. Enum: `Program`, `DocType`, `Family`, `FamilySource`, `VersionKind`, `GlyphHealth`, `PageSource`, `PageOutcome`, `EvidenceSubject`, `EvidenceStatus`, `EvidenceSource`, `Independence`, `CheckLevel`, `RecordStatus`, `FileStatus`, `ReasonLevel`, `RunStatus`, `ReasonCode`. Modelli: `ReasonInfo`, `ReasonView`, `SourceFile`, `SourceRef`, `VersionRef`, `DocumentRef`, `Rejection`, `BBox`, `TextLine`, `TextSpan`, `TableCell`, `StepVersion`, `PageProfile`, `PageText`, `PageResult`, `PipelineVersion`, `ManualExtraction`, `CellRef`, `RowStatus`, `DrDecision`, `DrHeader`, `DrRecommendation`, `DrAttachment`, `DrDoc`, `ProcedureSection`, `ProcedureTable`, `ProcedureFigure`, `ProcedureDoc`, `SpRow`, `SpExtraction`, `TmPlate`, `TmExtraction`, `RdrTemplate`, `RdrDetectedType`, `RdrSection`, `DecisionTextSource`, `RdrSectionPage`, `RdrFigure`, `RdrExtraction`, `Location`, `Evidence`, `CheckResult`, `ExtractionRecord`, `FileOutcome`, `RunReport`. `reason_view(code)`; `DocumentRef.document_key()`, `PipelineVersion.fingerprint()`. Protocolli `ReaderSession`, `DocumentReader`; errori di lettura, archivio, report. |
| `notify.py` | `NotifySettings.from_env(environ)`; `photo_line(report)`, `build_notification(report, report_key)`, `notify_run(notifier, report, report_key, settings)`. Classi `Notification`, `Notifier`, `FakeNotifier`, `NotifyOutcome`. |
| `notify_sns.py` | `SnsNotifier.send(notification)`; `is_topic_arn(value)`; `sns_subject(subject)`; `notifier_from_env(environ, client)` → adattatore o `None`. |
| `pipeline.py` | `run_batch(files, settings, reader, store, clock, extractors)` → report; `process_file(...)`; `read_pages(reader, data)`; `check_completeness(page_count, pages)`. |
| `report.py` | `build_run_report(...)` → `RunReport`; `render_markdown(report)`; `write_report(report, out_dir)` (JSON e Markdown). |
| `report_page.py` | Report leggibile della pubblicazione. `resolve_withheld_reason(code)`, `resolve_check_reason(code)`, `build_publication_report(run, publish, previous)`, `report_title(report)`, `counts_line(report)`, `row_reasons(row)`, `render_page(report)`, `write_publication_report(store, prefix, report)`. Tipi `ReasonText`, `ReasonLine`, `FileRow`, `WithheldRow`, `CheckRow`, `CorrectionRow`, `DeltaView`, `PublicationReport`, `ReportWriteError`. |
| `runtime.py` | Servizi concreti. `Buckets.from_env(environ)`; `notify_topic(environ)`; `aws_run_factory(environ)`. |
| `source.py` | Contratto della sorgente. `SourceBucket.list(prefix)`, `.read(key, version_id)`. Tipi `ObjectInfo`, `ObjectRead`, `SourceNotFound`, `SourceTemporaryError`, `ListingInterrupted`. |
| `store.py` | `record_key(program, doc_type, sha256, fingerprint)`; `serialize_record(record)` → byte JSON; protocollo `ExtractionStore.get/put`; `LocalExtractionStore.get/put`. |

### `src/ingestion/readers/`

| File | Cosa fa |
|---|---|
| `cross_check.py` | Confronta letture PDF. `extract_tokens(text)`, `normalize_token(token)`, `cross_check(page_number, pdfium_lines, plumber_words, cells, table_boxes, plumber_flow)` → `PageCrossCheck`. |
| `doc.py` | Word vecchio: `read_doc(data)` → `LegacyDoc`. |
| `docx.py` | `is_heading_style(style)`; `read_docx(data, limits)` → `DocxContent`. Modelli `DocxLimits`, `DocxParagraph`, `DocxTable`, `DocxFigure`, `DocxError`. |
| `pdf.py` | `line_key(text)`; `PdfReader.open(data)` → `PdfSession` (pagine, testo, confronto, immagini). |
| `visual.py` | Lettura visiva con il modello. `build_page_text(page_number, out, settings)`; `VisualReader.read_page/read_pages/read_page_report`; `is_incomplete(results)`. Dati `VisualPageOutput`, `VisualTable`, `VisualTablePageOutput`, `VisualReadSettings`, `VisualPageInput`, `VisualPageReport`. |
| `visual_pdf.py` | Lettura nativa più visiva. `reader_version(settings, cross)`; `VisualPdfReader.open(data)`. |

### `src/ingestion/extractors/`

| File | Cosa fa |
|---|---|
| `adapters.py` | `sp_extractor(client, model_id)`, `tm_extractor(client, model_id, render)`, `dr_extractor(client, settings, inventory)`; `extract_dr_procedure_bytes(ref, data, extension)`. Tipi `Extracted`, `TypedExtractor`. |
| `dr.py` | DR e procedure. `load_prompt()`, `extract_dr(document, pages, client, settings)`, `check_dr(...)`, `link_dr_procedures(dr, procedures)`, `extract_procedure(...)`, `procedure_from_legacy(...)`, `check_procedure(doc)`. Modelli `DrFinding`, `DrResult`, `ProcedureEntry`, `DrLink`. |
| `manual.py` | `extract_manual(document, pages)`, `check_manual(document, extraction)`. |
| `rdr.py` | RDR e layout. `pipeline_version(settings)`, `build_record(key, ref, pipeline, result)`, `load_prompt(name, version)`, `read_layout(pdf, settings)`, `section_text(layouts, page_numbers)`, `detect_template(text)`, `slice_decision(section, start_anchor, end_anchor)`, `parse_rdr_no(raw)`, `check_counters(pages)`, `check_rdr(extraction)`; `RdrExtractor.extract(document, pdf)`. |
| `repair.py` | RN/RI. `type_from_code(code)`, `build_sections(page_markdown)`, `build_figures(page_markdown)`, `extract_repair(document, pages)`, `check_repair(document, extraction)`. Modelli `RepairSection`, `RepairFigure`, `RepairExtraction`. |
| `repair_completeness.py` | `word_coverage(transcription, source_texts)`, `numbering_gaps(markdowns)`, `issue_consistency(document_code, issue, markdowns)`. |
| `repair_reader.py` | `load_prompt(version)`, `text_only_page(item)`, `RepairReader.read_page/read_pages/read_page_report`. Modelli `RepairPageOutput`, `RepairReadSettings`, `RepairPageInput`, `RepairPageMeta`, `RepairPageReport`. |
| `repair_verify.py` | Fedeltà delle trascrizioni. `parse_markdown(page_number, markdown, step, model, prompt_version)`, `find_omitted(texts, boiler, flat)`, `judge_page(...)`. Tipi `ParsedMarkdown`, `PageJudgement`. |
| `sp.py` | SP. `parse_sp_name(stem)`, `sp_edition(document, document_key)`, `norm(text)`, `render_page_text(text)`, `header_signatures(pages)`, `classify_row(...)`, `failure_reason(exc)`, `call_page(...)`, `failed_page(...)`, `rows_check(...)`, `table_columns(pages)`, `missing_column_pages(pages)`, `visual_pages(pages)`, `extract_sp(...)`, `check_sp(...)`. Tipi `SpName`, `SpRowOutput`, `SpPageOutput`, `PageClient`, `PageIndex`, `TableColumns`. |
| `tm.py` | Targhe. `parse_tm_name(stem)`, `pick_tm_current(items)`, `extract_tm(...)`, `check_tm(extraction)`, `page_plate_codes(text)`, `uncovered_plate_pages(extraction)`. Tipi `TmName`, `TmChoice`, `TmPlateOutput`, `TmPageOutput`. |

### `src/ingestion/verify/`

| File | Cosa fa |
|---|---|
| `cross_read.py` | Seconda lettura e confronto. `frame_line(line, page_number)`, `reading_of_output(output, page_number)`, `reading_of_page_text(text)`, `compare(first, second)`; `CrossReader.check(page_number, first)`. Tipi `CrossPageOutput`, `CrossReadSettings`, `Reading`, `CrossVerdict`. |
| `evidence.py` | Prova dei dati estratti. `extract_candidates(text, claim)`; `ProofToken.in_units(wanted)`; `verify_evidence(page_number, proof, model_text, claims, model_saw_text, layer_disagreement, model_rows)`. Tipi `Claim`, `ModelRow`, `FindingKind`, `Finding`, `PageVerdict`. |

### `src/ingestion/publish/`

| File | Cosa fa |
|---|---|
| `corrections.py` | Correzioni. `parse_instant(value)`, `correction_key(...)`, `load_correction(...)`, `write_correction(...)`, `store_loader(...)`, `apply_correction(record, loaded)`, `apply_corrections(items, load, previous_entries)`, `apply_ej200_corrections(...)`, `publish_with_corrections(...)`. |
| `policy_civil.py` | `select_civil(items, inventory, preferred_fingerprint)` → selezione e trattenuti; `pick_sp_editions(rows)`. Tipi `PublishableRecord`, `Inventory`, `WithheldItem`, `Selected`, `CivilSelection`, `SpTableEdition`, `SpEditionChoice`. |
| `policy_ej200.py` | `split_issue(code)`, `parse_issue_number(issue)`, `split_text(text, limit)`, `rdr_chunks(...)`, `plan_ej200(candidates, include_needs_review)`, `apply_inventory(candidates, inventory)`. Tipi `Ej200Candidate`, `Ej200Withheld`, `Ej200Planned`, `Ej200Plan`. |
| `rollback.py` | `snapshot_ids(keys, base)`, `rollback(...)`, `release_hold(...)`, `plan_prune(...)`. |
| `sheet.py` | `sheet_to_corrections(rows, resolver, reviewed_by, clock)` → `SheetResult`. |
| `snapshot.py` | `doc_path(...)`, `kb_prefix(...)`, `content_from_civil(selection)`, `content_from_ej200(plan, gone)`, `build_snapshot(content)`, `drop_exceeds(...)`, `verify_snapshot(...)`, `publish(...)`. |

### `src/ingestion/knowledge/`

| File | Cosa fa |
|---|---|
| `__init__.py` | Descrive il pacchetto. |
| `build.py` | `dump_json(value)`, `parse_aliases(data)`, `build_index(program, entries, version, aliases, rules, skipped)`; `KnowledgeIndex`. |
| `cli.py` | `load_rules(path)`; `main(argv)`. |
| `codes.py` | `normalize_code(value)`, `digest(identity)`, `file_name(label)`, `is_safe_name(value)`. |
| `entries.py` | `ManualDoc`, `TagRow`, `SheetRow`, `DrRow`, `CatalogDoc`, `Entries` (`extend`); `status_flags(status)`, `dr_procedure(decision)`, `edition_rank(label)`. |
| `ingestion.py` | `document_id(key, relative_folder)`, `read_ingestion_folder(folder, program)`, `read_ingestion_records(records, program)`. |
| `publish.py` | `publish_index(store, root, index, max_drop_percent, keep, workers)` → `PublishResult`. |
| `report.py` | `IndexReport.counts()`, `.to_json()`, `.render()`. |
| `run.py` | `knowledge_root(program)`; `publish_run_index(store, program, bundles, version, max_drop_percent, keep)`. |
| `sources.py` | `read_folder(folder, program)`. |
| `stores.py` | `Store`, `MemoryStore`, `LocalDirStore`, `S3Store`: `read`, `write`, `write_if_match`, `write_if_absent`, `list_keys`, `delete` (in memoria anche `all_keys`). |
| `text.py` | `page_marker`, `unread_page`, `split_lines`, `pages_text`, `markdown_pages_text`, `scan_tasks`, `task_ranges`; `TaskRules` con `opening`, `is_toc`, `looks_like_heading`. |

## 3. Comandi

- **Giro:** `python -m ingestion.cli`
  - `run --program`
  - `review --program --sheet --reviewer --yes`
  - `rollback --program`, poi `--to` oppure `--release-hold`; `--allow-unmarked`, `--requested-by`,
    `--released-by`, `--reason-code`, `--yes`
  - `publish --program`
- **Indice:** `python -m ingestion.knowledge.cli`
  - `costruisci --programma --da --formato --alias --regole --versione --a`
  - `pubblica`: le stesse, più `--cartella-store` oppure `--bucket`, `--base`, `--radice`,
    `--max-calo`, `--tieni`, `--paralleli`, `--rapporto`
- **Container:** avvia `python -m ingestion.cli`. **Notebook** `avvio_sagemaker.ipynb`: prepara e
  lancia `run`.
- Strumenti locali in `tests/integrazione/` (non si copiano): `ingest_folder.py`,
  `produci_record_sp_dr.py`, `prova_mirata_sp.py` e altri controlli e misure.

## 4. Impostazioni (variabili d'ambiente)

| Dove | Variabili |
|---|---|
| `Settings.from_env` | `INGESTION_PROGRAM`, `INGESTION_SOURCE_PREFIX`, `INGESTION_STORE_ROOT` |
| `RunConfig.from_env` | `INGESTION_CROSS_MODEL_ID`, `INGESTION_SOURCE_PREFIXES`, `INGESTION_MODEL_SPEND_CAP_USD`, `INGESTION_RUN_WORKERS`, `INGESTION_MODEL_ID`, `INGESTION_MODEL_REGION` |
| `ModelSettings.from_env` | `INGESTION_MODEL_ID`, `INGESTION_MODEL_REGION`, `INGESTION_MODEL_MAX_ATTEMPTS`, `INGESTION_MODEL_SCHEMA_RETRIES`, `INGESTION_MODEL_BACKOFF_BASE_S`, `INGESTION_MODEL_BACKOFF_FACTOR`, `INGESTION_MODEL_BACKOFF_MAX_S`, `INGESTION_MODEL_READ_TIMEOUT_S`, `INGESTION_MODEL_CONNECT_TIMEOUT_S`, `INGESTION_MODEL_MAX_TOKENS`, `INGESTION_MODEL_EFFORT`, `INGESTION_MODEL_SPEND_CAP_USD`, `INGESTION_MODEL_SPEND_LEDGER`, `INGESTION_MODEL_RUN_ID` |
| store AWS | `INGESTION_SOURCE_BUCKET`, `INGESTION_STORE_BUCKET`, `INGESTION_STORE_PREFIX` |
| notifiche | `INGESTION_NOTIFY_TOPIC_REF` |

Altri file letti: i prompt di testo; `aliases.json` e `regole.json` (facoltativi, indice); il
foglio CSV per `review`. Le credenziali AWS dalla catena normale dell'SDK.

## 5. Servizi esterni

- **S3:** `aws_adapters.py` (elenca, legge, scrive con condizioni, cancella); `knowledge/stores.py`
  (store dell'indice).
- **Bedrock:** `llm.py` (chiamate `converse`, controllo delle risposte, retry, spesa); lettori ed
  estrattori passano da qui.
- **SNS:** `notify_sns.py` (notifica del report).
- **Librerie locali:** PDFium, pdfplumber, python-docx, parser XML.

## 6. File scritti

**Ingestion** (`<percorso>/<tipo>/<documento>`):

- `.json`: il record, UTF-8. Campi principali: `schema_version`, `record_key`, `document`,
  `pipeline`, `extraction`, `evidence`, `checks`, `status`, `complete`, `reasons`.
- `.md`: pagine, sezioni e tabelle in Markdown.
- `.source.json`: nota di completamento (`sha256`, `revision`, `doc_type`, `json`, `markdown`,
  `files`, `status`, `run_id`).
- `report.json` e `report.md` del giro: `run_id`, `program`, tempi, pipeline, conteggi, file e
  stato; per file stato, motivi, pagine, hash, riuso e duplicati, misure.
- Dal giro anche `knowledge.md` e, se c'è, il registro della spesa `.jsonl`.

**Indice** (`costruisci` in una cartella, con `rapporto_indice.json` e `.md`; `pubblica` in una
nuova versione e sposta `current.json`):

- civile: `manifest.json` (`format`, `version`, `documents`); `documents/<nome>.md`; `tasks.json`
  (`manual`, `task`, `line_start`, `line_end`); `machine_tags.json` (`tag`, `function`,
  `needs_review`); `process_sheets.json` (`code`, `edition`, `treatment`, `engine_families`,
  `needs_review`); `dr_recommendations.json` (`serial_number`, `conditions`, `procedure`,
  `reference`, `manual`, `tasks`, `needs_review`);
- EJ200: `catalog.json` (`code`, `kind`, `issue`, `document_id`, `content_hash`, `title`,
  `published`, `partial`, `references`); testo in `text/<id>/<hash>.md`;
- puntatore `current.json`: `format`, `program`, `version`, `path`, `fingerprint`, conteggi
  (`documents`, `tasks`, `tags`, `sheets`, `dr`), `history`;
- `aliases.json` è un ingresso, non un'uscita. Non si scrive `uncertainty.json`.

**Snapshot** (`publish`, separato dall'indice): `contents.json`, `withheld.json`,
`index/task_codes.json`, un file per documento in `docs/`, `current.json`, metadati di rollback,
blocco e correzioni; report di pubblicazione in JSON e Markdown.

## 7. Dipendenze e test

- Uso: Pydantic, pdfplumber, pypdfium2, python-docx, boto3. Sviluppo: pytest, ruff, PyYAML.
  Esperimenti: matplotlib, NumPy, pandas, Pillow.
- Test sul PC: `.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider`; stile:
  `.\.venv\Scripts\python.exe -m ruff check src tests eval`. pytest parte da `tests/`, aggiunge
  `src` e `tests` al percorso e blocca la rete nei test.
