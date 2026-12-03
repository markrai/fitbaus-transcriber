# Optional STEM enrichment foundation

**Consolidated checkout:** research lives in `research/stem/`; use `python -m research.stem...` from repository root or the existing `python -m stem...` commands from `legacy-heavy/`. All relative private work paths in historical examples assume `legacy-heavy/` as working directory. Use explicit `--work-dir`/output paths when running from root. Corpus and fixtures are in this package; no `.upstream` checkout is needed. Existing historical measurements and pinned source references below are retained as evidence, not current setup requirements.


**Development status:** the corpus/identity-recognition research remains suspended and is not invoked by the application. The separate S.2 explicit-notation path is under active development; it is not yet invoked by the application. Run `python ci.py stem` or `python ci.py renderer` explicitly. Ordinary CI excludes dormant STEM tests. Ebook-assisted enrichment is the active approach; the renderer may be reused after independent qualification.

This package is independent of the normal transcription workflow. No corpus is downloaded, loaded or consulted by app.py or heavy.py. No LLM, GPU, renderer or external dependency is needed for dictionary inspection.

## Local inspection

    python -m stem
    python -m stem --text "Einstein showed that E equals M C squared."

The curated seed has 20 independently authored entries. Each has a stable ID, category, name, LaTeX and explicit spoken aliases. The compiler rejects conflicting aliases and unapproved sources and emits a deterministic content digest. The matcher only accepts a complete sentence-like expression, optionally following a limited explicit introduction. Matching is deliberately conservative, case-insensitive for spoken aliases and not a general mathematical parser. It does not match cross-cue expressions, infer equations from topics, or repair mathematical errors. Offsets are Python Unicode code-point offsets into unchanged source text. LaTeX screening is lexical and structural, not a proof of mathematical correctness or a full renderer security boundary.

## Structured authoring corpus (S.0F.2A)

The 20 seed concepts now also exist as one file per concept under corpus/mathematics and corpus/physics. Their original IDs, exact TeX and spoken aliases are preserved. Conditions and symbol meanings are initial drafts, with separate pending mathematical and recognition reviews. The existing curated.json remains unchanged and is the only dictionary loaded by the prototype matcher.

    python -m stem.corpus_model

The validator reports deterministic content identity and review counts, checks normalized alias collisions, stable IDs, directory metadata, references and review digests. See corpus/CONTRIBUTING.md and corpus/schema.json. The authoring corpus is not a production release; successful validation does not establish mathematical correctness or renderability. NMFT and Wikidata remain discovery sources only. New authoring entries will not affect recognition until the production compiler and qualification gates are implemented.

## Mathematics expansion (S.0F.2B)

The structured corpus includes 49 additional independently authored mathematics concepts (53 representations) covering algebra, geometry, trigonometry, calculus, linear algebra, probability and statistics. All new entries have explicit conditions, symbol descriptions and edition-specific OpenStax reference locators. References are research leads, not completed independent reviews; new source registry entries remain pending_review. No textbook prose or NMFT templates were copied. New spoken aliases are intentionally empty until recognition qualification. Multiple forms of a concept remain distinct representations (e.g. finite and infinite geometric sums, cosine double-angle forms and the two parts of the fundamental theorem of calculus).

The legacy 20-entry seed and matcher are unchanged. S.0F.2D will independently verify the mathematics, source locators and source admission, including the known pitfalls from the earlier corpora. Rendering and spoken-alias qualification are later steps.

## Physics expansion (S.0F.2C)

Add 33 independently authored physics concepts (34 representations) across mechanics, gravitation, fluid dynamics, thermodynamics, electromagnetism, optics, relativity and quantum mechanics. Each representation states its physical domain, sign conventions, assumptions and symbol meanings where applicable, with a University Physics chapter-equation reference lead. In particular, the thermodynamic first law defines work done by the system as positive; gravitational force is a magnitude; uncertainty uses standard deviations; the Lorentz force has separate full and magnetic-only representations.

The textbook reference sources remain pending_review. The current OpenStax web editions identify their content as noncommercial/share-alike; do not copy or treat textbook prose, illustrations or templates as permissively licensed corpus data. Only independently authored standard mathematical facts and notation are included. All new review records remain pending, and new aliases are intentionally empty. The legacy seed, runtime matcher, renderer and normal transcription workflow are unchanged. Independent mathematics/physics verification, source admission, reference checking, rendering and recognition qualification remain separate gates.

## Algebra mathematical review (S.0F.2D.1)

Review the 13 algebra concepts and their 14 representations by direct derivation and textbook cross-check. The mathematical review records contain original derivations, exact content digests and reference locators. The quadratic formula conditions explicitly cover complex roots and the real-discriminant criterion. Recognition review remains pending for every representation. No renderer or runtime approval is implied.

Reference-only registry entries use a separate _reference ID, admitted solely for bibliographic citation to independently authored mathematical facts. The corresponding original textbook source records remain pending_review for any content reuse. This is not permission to redistribute textbook content. Other subjects retain their existing pending reviews.

## Geometry and trigonometry mathematical review (S.0F.2D.2)

Review 15 concepts and 17 representations, with independently written derivations, textbook cross-checks and content-bound mathematical review records. Preserve every existing formula, representation ID and spoken alias. Clarify the disk and solid-ball domains, orthonormal coordinates and coincident endpoints. Confirm the tangent addition denominator conditions, the positive square root in Heron's formula and the nondegenerate triangle requirement for the laws of sines and cosines. The four migrated geometry concepts gain external reference locators while retaining original provenance.

The cumulative proposed mathematical approvals are 31 of 107 representations. Recognition and rendering remain unqualified. Bibliographic-only reference admission does not grant permission to reuse textbook content.

## Calculus and complex analysis mathematical review (S.0F.2D.3)

Review 17 concepts and 18 representations using direct derivations or explicit reference evaluation, external reference cross-checks and content-bound mathematical review records. Preserve all existing LaTeX, stable IDs and spoken aliases. Taylor series equality now requires analyticity on a connected interval and evaluation strictly inside the convergence radius. Clarify continuity at endpoints for the definite-integral theorem and the common variable and additive constant for integration by parts. The Basel sum uses the exact NIST DLMF zeta definition and value rather than claiming a new derivation; Euler's identity is cross-checked against DLMF 4.14.3. The four migrated seed concepts retain original provenance with added external references.

Cumulative proposed mathematical approvals: 49 of 107 representations. Recognition and rendering remain unqualified. Bibliographic-only reference admission does not grant content reuse rights.

## Linear algebra, probability and statistics mathematical review (S.0F.2D.4)

Review the remaining 13 mathematics concepts and representations. Include direct derivations or definition-based checks, reference cross-checks and content-bound mathematical review records. Verify matrix inverse by multiplication in both orders, binomial and Poisson normalization, the normal density change of variables and the unbiasedness of the corrected sample variance under iid finite-variance sampling. Clarify finite real-valued support, nonnegative integer trial count, positive conditioning probabilities and the distinction between standardization and normality. Preserve all LaTeX, stable IDs and spoken aliases. Use precise OpenStax sections and NIST statistical handbook distribution references; bibliographic admission does not authorize copying textbook content.

All 62 mathematics representations now have proposed mathematical approvals, leaving 45 physics representations pending. Recognition and rendering remain unqualified; the legacy runtime is unchanged.

## Classical physics mathematical review (S.0F.2D.5)

Review 23 representations in mechanics, gravitation, fluid dynamics and thermodynamics. Distinguish empirical model laws and definitions from mathematical derivations. Cross-check the classical physics equations against University Physics Volumes 1 and 2 and the one-dimensional conduction equation against MIT 18.303, The 1-D Heat Equation, section 1.1. Record the derivations and content-bound review digests, with bibliography-only source admission.

Clarify nonrelativistic and constant-mass assumptions, positive mass and separation, constant-density streamline flow, phase speed versus group speed, spring extension conventions, conduction-only heat transfer, thermodynamic work sign, process heat capacity and the first-order thermal expansion approximation. Preserve formula strings, IDs and spoken aliases. No textbook prose or figures imported.

Cumulative proposed mathematical approvals: 85 of 107 representations; 22 remain in electromagnetism, optics, relativity and quantum mechanics. Recognition and rendering remain unqualified; the runtime matcher and legacy seed remain unchanged.

## Electromagnetism, optics and modern physics mathematical review (S.0F.2D.6)

Review the remaining 21 concepts and 22 representations: nine electromagnetic concepts (ten forms), three optics, five relativity and four quantum mechanics. Distinguish empirical laws and constitutive models from mathematical derivations, and add independently authored review evidence tied to exact content digests. Correct the full Lorentz-force reference to University Physics Volume 2 section 16.1 and retain the magnetic-only form's separate chapter reference. Check the uncertainty principle against Volume 3 chapter 7, and clarify canonical operator domains and intrinsic state standard deviations. Specify rest versus total energy, simultaneous endpoint measurements, photon frequency/frame, ideal photoemission threshold, paraxial and far-field approximations, and electrical sign conventions.

Cumulative proposed mathematical approvals: 107 of 107 representations across 102 concepts. No new formulas, aliases, or runtime changes. Bibliographic-only source admission does not authorize copying reference content; the content source records remain pending. Approval is an authoring-level review record, not independent human certification, rendering qualification, recognition qualification or production release approval. S.1A is next: a deterministic compiler with explicit admission gates and stable representation identities.

## Deterministic dictionary compiler (S.1A)

    python -m stem.compiler --summary
    python -m stem.compiler

The compiler validates the complete structured authoring corpus and its source registry first. It emits a new versioned candidate artifact to standard output (canonical ASCII JSON plus a final newline), or a concise summary with --summary. Explicitly redirect standard output to a local work file if an artifact is needed; the compiler never writes files itself. No network, model, GPU, npm installation or renderer execution is required.

Only representations with current approved mathematical and recognition reviews, admitted references and nonempty explicit spoken aliases can enter the candidate dictionary. Invalid review digests, source admission, global alias collisions or malformed corpus data fail the entire build. Approved entries must also pass the existing renderer TeX preflight; failure is a build error, not a silent omission. That lexical preflight is not rendering qualification or a sandbox. Each candidate retains its stable concept:representation ID, exact TeX, normalized sorted aliases and both review digests. Names, tags and alternate names do not create recognition triggers. Exclusions include precise reasons, which may overlap. The artifact binds the complete validated authoring corpus, source registry metadata, compiler version and matcher version; artifact_sha256 hashes the canonical payload without the artifact_sha256 field or final newline.

All 107 current representations have mathematical review records but recognition is still pending, so the initial candidate dictionary is intentionally empty. An empty candidate build is valid, not a release. release_qualified is always false: rendering evidence, recognition qualification and distribution gates must still be implemented. The old curated.json prototype, matcher and normal transcription path are unchanged. No compiled-candidate artifact is consumed by the runtime. The shared CI unit suite tests the compiler with isolated fixtures and the actual repository corpus, without generating persistent reports.

## Maintainer spoken-alias generation (S.1B)

Run Ollama locally on the maintainer workstation with a locally installed model. Disable Ollama cloud features in the server configuration (OLLAMA_NO_CLOUD=1) for an offline run. The tool talks only to 127.0.0.1:11434 and never downloads a model, sends book text, calls a remote API directly or installs a dependency. Select the exact installed name using ollama list. Use ollama ps separately to verify GPU placement; the generator does not force or certify GPU residency. A model suitable for precise mathematical recitations is preferred.

    ollama list
    python -m stem.generate_aliases --model qwen2.5-coder:32b --output work/stem-aliases/pilot --max-new 5
    python -m stem.generate_aliases --model qwen2.5-coder:32b --output work/stem-aliases/pilot

The model name above is an example; use an actual locally installed model. The second command resumes the same plan, completing remaining representations. Default is up to eight proposed aliases per representation; --count accepts 1 through 16 and is part of the plan. Use a new output directory when model, prompt, corpus, source registry or count changes. The native Ollama chat and model-list APIs provide structured JSON and model metadata: https://docs.ollama.com/api/chat and https://docs.ollama.com/api/tags.

The tool creates plan.json, one bounded atomic checkpoint per completed representation under responses/, and candidates.json (the current candidate report). Keep one process per output directory. The immutable plan binds the reviewed mathematical content, source registry, existing aliases, prompt/options, model digest and reported Ollama version. Resume validates checkpoints and checks model identity before and after generation; identity is server-reported, not proof of inference or determinism. A malformed or truncated response stops the run without committing that response. Earlier checkpoints survive. After a failed run, the report may reflect an earlier successful invocation; rerun to refresh it. An incomplete report must not be used for final collision adjudication.

Only mathematically approved representations with pending recognition review are selected. The report classifies normalized aliases, already-existing phrases, duplicates, generic names, missing explicit relation words, invalid aliases and cross-representation collisions (including collisions with existing authored aliases). All accepted-looking proposals remain candidate_only. Exact collision checks are not semantic verification; a candidate can still be mathematically wrong or match ordinary prose. A later recognition qualification phase must independently review recitation fidelity and measure false positives and transcription coverage before any alias is admitted. No source file, review status, legacy dictionary, normal transcript or runtime is changed. CI exercises the workflow with mock responses only, without running Ollama.

## Direct spoken-recitation vetting (S.1B.1)

The preferred workflow is direct maintainer-assisted recitation authoring and semantic scope review of the verified corpus, not mandatory GPU generation. The five-representation Ollama pilot demonstrated that lexical acceptance does not establish correct grouping. Preserve that experimental baseline; no further inference is necessary for the curated corpus.

The first batch revises arithmetic sequence, arithmetic series, binomial theorem, difference of squares and Euler's identity. It provides 14 deliberately scoped phrases, with exact equations, mathematical review digest bindings, scope reasoning and negative examples in tests/fixtures/stem_recitation_pilot.json. The two ambiguous inherited Euler phrases are replaced only in the structured corpus. The legacy prototype remains unchanged. CI runs the actual matcher against positive and negative fixtures using a test-only dictionary and checks that unqualified rows remain excluded by the candidate compiler.

Authoring rubric: say explicit subscripts; preserve the base and end of compound exponents; identify numerator and denominator scope; group sums and products; state both summation bounds, signs and variable names. Prefer distinct correct recitations over filling a quota. For every phrase, reconstruct the expression and consider an alternative parse. A mathematically plausible alternative is grounds to exclude or rewrite it. A later independent or blind review may catch correlated authoring errors, but this batch does not claim independent inference or formal recognition qualification.

Recognition reviews remain pending; S.1C still requires actual transcription coverage, broader negative cases and release gates. No GPU, Ollama, additional API account or model download is needed for the direct authoring path. The optional existing generator is retained unchanged for reproducing the pilot.

## Algebra recitation review (S.1B.2)

Complete direct scope review for the remaining nine algebra concepts (ten representations), including both geometric series forms, logarithm identities, the quadratic formula and squares of sums and differences. The structured quadratic alias is replaced because its radical and denominator boundaries were implicit; the legacy prototype remains unchanged. Explicitly distinguish logarithm bases from arguments, the finite and infinite summation bounds, exponent grouping and the signs of the middle polynomial terms.

The tracked tests/fixtures/stem_recitation_algebra.json holds 21 reviewed recitations and 31 counterexamples. The fixture-driven matcher tests discover all stem_recitation_*.json fixtures, check unique representation coverage, exact formula and mathematical digest bindings, and exercise positive spans and negative rejection across the combined test dictionary. Cumulative scope-reviewed coverage: 15 of 107 representations, with all 14 algebra representations plus Euler's identity reviewed. Recognition approval is still pending. No runtime or inference changes.

## Geometry and trigonometry recitation review (S.1B.3)

Complete direct scope review of seven geometry and ten trigonometry representations. Keep the existing formulas and mathematical review values unchanged. Make coordinate and radical grouping explicit, distinguish ordered pairs from scalar sums, separate trigonometric function powers from powers of arguments, and preserve each of the three cosine double-angle representations. Use explicit side and angle roles where spoken letter case cannot distinguish the two. The reciprocal law of sines is a valid related identity but is not an alias of the stored form. Defer ambiguous and homophonic circle-area variants to later ASR qualification; the legacy prototype remains unchanged.

The geometry and trigonometry review fixtures add 37 scope-reviewed recitations and 50 negative examples. Cumulative review covers 32 of 107 representations, 72 recitations and 100 negative examples. The existing fixture discovery and matcher tests apply without changes. These are direct scope reviews, not speech-transcription or independent blind-review evidence. Recognition remains pending; no runtime, inference or publication change.

## Calculus recitation review (S.1B.4)

Directly scope-review 17 calculus representations in 16 concepts. Preserve the original LaTeX and mathematical review digests. Explicitly distinguish the derivative of a composition from derivatives evaluated at the wrong point, the two fundamental theorem forms, lowercase integrand f from uppercase antiderivative F, limit targets, differential variables, subtraction order and numerator scope. In the Taylor series the parenthesized superscript denotes derivative order, not exponentiation; in sine and cosine series the alternating factor has base negative one and each factorial covers its entire index expression. The exact source conditions remain unchanged.

The calculus fixture adds 34 reviewed recitations and 51 counterexamples. Cumulative scope review covers 49 of 107 representations, 106 aliases and 151 negative examples. Existing fixture discovery tests check positive recognition and negative rejection. No recognition approvals, runtime changes or external inference are introduced.

## Linear algebra, probability and statistics recitation review (S.1B.5)

Complete direct scope review of the remaining 13 mathematics representations. Distinguish matrices from their entries, preserve row order and signs in the two-by-two inverse, distinguish conditional from joint probabilities and combinations from ordered selections, and explicitly identify random variables, support indices, factorial arguments, weighted squared deviations, sample versus population quantities and both grouped factors of the normal density. The original mathematical definitions, conditions, LaTeX and mathematical approval digests remain unchanged.

The linear algebra, probability and statistics fixtures add 26 recitations and 39 counterexamples. All 62 mathematics representations now have direct recitation scope reviews, comprising 132 aliases and 190 negative examples. The existing fixture-driven matcher tests discover these additions. Recognition approval remains pending; this is not independent blind review or measured ASR performance. No runtime or inference changes.

## Classical physics recitation review (S.1B.6)

Directly review all 23 representations in mechanics, Newtonian gravity, fluid dynamics and thermodynamics. Preserve the exact formula strings, stable identities, conditions and mathematical review digests. Distinguish signed scalar components from vectors, phase speed from group speed, net force and net work from individual forces, gravitational constant G from acceleration g, force magnitude from potential energy, and heat entering the system from work done by the system. Preserve radical and denominator boundaries, initial-state indices, temperature differences and partial derivative orders. Literal spoken symbols remain supported where unambiguous within the stored representation. Withhold several underspecified inherited physical descriptions from the structured corpus; the legacy prototype remains unchanged.

Four subject fixtures add 51 scope-reviewed recitations and 71 negative examples. Cumulative review covers 85 of 107 representations, 183 aliases and 261 negative examples. Existing fixture-driven tests exercise the exact matcher against these cases. Recognition approval remains pending; this is not independent blind review or measured speech-transcription qualification. No runtime, publication or inference changes.

## Electromagnetism, optics, relativity and quantum mechanics recitation review (S.1B.7)

Directly review the remaining 22 representations. Preserve vector directions and ordered cross products, the absolute value and vacuum permittivity in Coulomb's force magnitude, closed-surface electric flux, the sign of Faraday's derivative, optical indices and reciprocal distances, the rest-versus-total energy distinction, proper-time and coordinate-time intervals, Planck versus reduced Planck constant, and the inequality between position and canonical momentum standard deviations. Keep the full and magnetic-only Lorentz force representations distinct. Withhold underspecified inherited aliases in the structured corpus; preserve the legacy prototype and all exact mathematical content.

Four subject fixtures add 48 scope-reviewed recitations and 68 negative examples. All 107 representations now have direct recitation scope reviews, comprising 231 aliases and 329 negative examples. Exact normalized alias uniqueness and positive/negative collisions were checked across all 16 fixtures. Recognition approval remains pending; these recitations and counterexamples are not independent blind-review evidence or real ASR measurements. S.1C must qualify the recognition behavior and build the admission evidence before release. No runtime, publication or inference changes.

## Recognition qualification baseline (S.1C.1)

    python -m stem.qualify_recognition --summary
    python -m stem.qualify_recognition

The maintainer-only harness loads all structured concepts and scope-review fixtures, requires exact formula, mathematical digest and alias parity for every representation, and constructs an isolated qualification dictionary. It does not load the legacy prototype or bypass the production compiler. The actual sentence matcher is evaluated with all authored positive aliases and negative examples, capitalization and whitespace variants, Unicode prefix/source-span checks, prefix and suffix mutations, and adjacent pairs of representations. Metrics count exact representation ID, code-point start/end and LaTeX matches; an incorrect ID or span counts as both a false positive and false negative. Undefined precision/recall is null. Report identity binds corpus, registry, fixtures, per-representation recognition digests, matcher version and implementation source hashes.

Separately evaluate conservative abstention challenges: negated and hypothetical introductions and arbitrary colon prefixes. The current sentence-v1 matcher may accept these because it is a lexical matcher, not a semantic context classifier. Challenge failures are explicit blockers, not silently counted as successes or used to inflate the authored regression metrics. These challenges test a proposed conservative context policy, not a claim that every quoted equation should be suppressed. S.1C.2 must resolve and qualify the context policy before admission. In the original S.1C.1 baseline, CLI exit zero meant the synthetic regression suite passed, and challenge failures did not break baseline CI. S.1C.2 supersedes that behavior: both suites must pass. The full report contains case IDs and counts, not narration text. --summary omits detailed failure rows and corpus bindings. No report file is created automatically.

Optional local transcription observations:

    python -m stem.qualify_recognition --observed work/stem-observations.json --summary

The observation JSON schema is fitbaus.stem.recognition-observations/v1 with provenance containing source, transcriber and labeling_method strings, and cases containing unique id, original text and expected annotations (id, start, end). Annotations use stable concept:representation IDs and nonoverlapping Python Unicode code-point offsets into the original text. Use an empty expected array for non-equation examples. Include independently labeled narration and difficult negatives, not just dictionary phrases; a correct equation that is missed should still be annotated. Preserve actual ASR spelling and punctuation. Do not commit private or copyrighted audiobook text. Example schema shape (synthetic, not observed ASR evidence):

    {
      "schema": "fitbaus.stem.recognition-observations/v1",
      "provenance": {
        "source": "local test",
        "transcriber": "manual example only",
        "labeling_method": "manual span annotation"
      },
      "cases": [
        {"id": "example-1", "text": "E equals M C squared.",
         "expected": [{"id": "physics.mass_energy:standard", "start": 0, "end": 20}]},
        {"id": "example-2", "text": "The chapter discusses energy.", "expected": []}
      ]
    }

The optional observation dataset is operator-declared, not independently authenticated, and its scores are separate from synthetic tests. No measured ASR accuracy is claimed until real observations are collected and independently reviewed. There is no automatic approval or threshold tuning in this baseline. Recognition and release qualification remain false. CI runs the deterministic baseline through unit tests without additional files, network, GPU or model calls. No corpus review status, compiler admission rules, legacy matcher or normal transcription behavior is changed.

## Context and sentence-boundary hardening (S.1C.2)

The sentence-v2 matcher deliberately favors precision over recall. It accepts a complete reviewed spoken alias by itself, or following an anchored formula/equation introduction (including a literal formula/equation colon or "is given by"). The two narrow historical attribution prefixes used by the legacy examples remain supported. Arbitrary trailing introduction searches and arbitrary colon prefixes are removed. Negation or hypothetical wording ahead of an introduction no longer permits a suffix match. This is an explicit lexical policy, not verification of a narrator's intent or a general language parser.

A period or exclamation mark followed by whitespace/end can terminate a candidate; a final unpunctuated fragment can also be considered. Questions, mixed punctuation, ellipses, embedded punctuation, semicolons and internal line breaks are not treated as safe equation boundaries. Obvious arithmetic continuation at the beginning of the next fragment or an unfinished operator at the end of the preceding fragment causes abstention. Separate complete sentences remain eligible, with exact original Unicode code-point offsets. No cross-cue recognition or normalization of punctuation into mathematical operators is attempted. A complete alias presented without its surrounding context can still be misleading; this bounded lexical policy cannot resolve every semantic qualifier or ASR punctuation error.

The qualification harness (version 2) adds anchored-colon and "is given by" positives for every alias and expands context abstention challenges to 14 per representation. Both the mandatory synthetic regression suite and the separate context challenge suite must pass for the CLI to exit zero. CI asserts both suites pass, including original legacy examples, original source spans, sentence isolation and CLI failure behavior. Synthetic success does not grant recognition approval; real transcription observations and admission criteria remain pending. No corpus aliases, review statuses, renderer, publication or normal transcription pipeline are changed. The legacy inspection CLI intentionally uses the hardened shared matcher.

## Existing checkpoint sampling (S.1C.3A)

Run from legacy-heavy/ after core CI, or use the canonical research package from the repository root. Stop any active transcription batch before sampling so the checkpoint snapshot is stable. No audio download, model initialization, GPU, network connection or VEGA credentials are needed.

    python -m stem.sample_checkpoints --inventory
    python -m stem.sample_checkpoints --name development.json --uniform 100 --targeted 100

The inventory scans the existing work directory's audio cache keys and known heavy profile hashes; use --work-dir for a custom checkpoint root. It reports hashed audio identity keys, inferred profile names, window/cue counts and covered milliseconds, not book titles or narration. It validates each checkpoint against the pinned TranscriptWindow contract, cache-key identity, aligned filename, coverage and bounded size. It supports interrupted runs with gaps; covered duration is not proof of a complete book or current library revision. Publication acknowledgements, unrelated work directories and unknown profile hashes are not used. Profile identity is inferred from the directory name, not independently attested. Use repeatable --book CACHE_KEY and optional --profile-key PROFILE_KEY to restrict the population. A malformed compatible checkpoint stops the scan.

Each sampled case preserves an entire original ASR cue, its timestamps, cue index, checkpoint digest, stable opaque ID and cache/profile keys. No text normalization or matching is used to select it. The uniform stratum uses a deterministic seed-based hash ranking across all eligible cues, not a formula filter. The second stratum uses broad mathematical word/symbol hints (including symbolic notation), excludes already sampled cues and is explicitly enriched, not representative of prevalence. Requests are caps, not guaranteed counts; the summary reports the actual sample sizes. Neither stratum has automatically assigned labels: expected is null, not an empty negative annotation. All output is candidate evidence only.

Window-level partitions are fixed by seed and audio cache key plus window start, independent of profile. Approximately one quarter of windows are reserved for holdout. Keep the default seed 42 and book/profile selection fixed between runs. Sample development first; do not inspect or tune against holdout until the alias/matcher policy is frozen:

    python -m stem.sample_checkpoints --partition holdout --name holdout.json --uniform 100 --targeted 100

Partitions are disjoint by window, not independent by audiobook; nearby content or multiple revisions can still correlate. The snapshot digest binds the scanned windows and their hashes. Changing inputs or seed changes the evidence population; compare snapshot identities before using results together. Avoid combining multiple profiles of the same audio for prevalence metrics. Separate strata in evaluation, and do not interpret formula-enriched precision/recall as library-wide rates.

Packs are written only to the ignored work/stem-qualification directory, using a new simple JSON filename; existing output is never overwritten. The terminal prints metadata and counts, not cue text. The pack contains private audiobook text: do not commit it, publish it, or share material you are not permitted to share. An interrupted write can leave an incomplete file; use a new filename and validate the pack digest. The sampler never modifies checkpoints. A subsequent review phase must label the cue text, check source and annotation fidelity, and convert completed annotations to the observation schema. No production dictionary admission or ASR accuracy claim is made here.

## Source-mapped mathematical tokenization (S.1D.1)

The development observations exposed the limits of whole-sentence aliases: all 4,110 synthetic cases passed, but the three labeled target mentions in the sampled audiobook were missed. The data covers only one audiobook and one exact target representation, not broad ASR accuracy. Holdout remains untouched.

The standalone stem.tokenizer module introduces a bounded, lossless lexical representation. tokenize(text) returns immutable typed tokens with a canonical lexical value, spoken/symbolic/raw form, original source substring and Python Unicode code-point start/end offsets. Concatenating all source substrings reconstructs the exact input, including whitespace, punctuation and unknown characters. Longest explicit spoken phrases take precedence over individual words and never cross line breaks. Digits and individual spoken number words share lexical values; superscript digits and squared/cubed share exponent tokens. Greek symbols retain case, named Greek letters are lexical candidates, and multi-letter words such as mc remain intact. Decimal spelling, variable case and unsupported Unicode are not silently normalized.

Tokenization is not recognition. Ordinary words such as a, I, one, over, equal and to the can have nonmathematical meanings. The latter is a POWER_HINT, not an asserted exponent boundary. No multiplication, number composition, variable renaming, homophone correction, exponent grouping, punctuation removal or equation inference is performed. Unknown words and symbols remain in the stream; they must not be skipped to create a match. Uppercase/lowercase spoken modifiers are separate tokens and not applied until structural interpretation. A parser must account for the complete selected span and abstain when meaning or scope is uncertain. Input is bounded to 32,768 code points and 8,192 tokens, rejecting NUL and surrogate code points. No external dependency, renderer, GPU or language model is needed.

Next: S.1D.2 typed expression AST and structural validation; S.1D.3 restricted spoken parser; S.1D.4 dictionary integration and controlled substitution; S.1D.5 bounded cross-cue assembly; S.1D.6 development and untouched holdout qualification. Existing matcher, compiler, corpus approvals, observation format and normal transcription pipeline remain unchanged. The tokenizer alone does not improve recognition scores or admit representations.

## Typed mathematical expression tree (S.1D.2)

The standalone stem.expression module defines immutable, source-spanned nodes for numbers, case-preserving symbols, unary and binary operations, powers, simple subscripts, single-argument allowlisted functions, explicit grouping, factorials and root-level relation chains. Fraction structure is represented as division; grouping and power nesting are explicit. Every node carries a half-open Python Unicode code-point span. The tree is a structural representation, not a solver or proof of mathematical validity.

validate(tree, source) enforces the exact node/operator/function types, bounded numeric literals and symbol vocabulary, source bounds, ordered nonoverlapping child spans, containment, prefix/postfix/group boundaries, root-only relations, valid relation arity and limits of 256 nodes and 32 levels. Shared nodes and cycles are rejected. Explicit operator gaps are required for relations and nonmultiplicative binary operations; adjacent children are permitted for multiplication and postfix notation. The validator does not prove token coverage, operator spelling, grouping correctness, semantic types, domain conditions or mathematical truth. Those checks belong to the parser and recognition policy; never use a constructed AST alone as evidence that an equation occurred in narration.

structural_key(tree, source) validates before creating a deterministic, span-independent nested tuple. Redundant grouping wrappers are omitted from that key, but the operand tree, order, signs, case, exact numeric spelling and relation operators remain distinct. No simplification, commutation, algebraic equivalence, variable substitution, numeric evaluation, arbitrary TeX or execution is performed. The AST permits explicit structures for future parsing, including factorials, without claiming the tokenizer currently recognizes every such form. Calculus binders, matrices, vectors, general indexed expressions and other advanced constructs remain dictionary-only or deferred.

Twelve focused tests cover Euler's explicit exponent structure, case and grouping identity, Unicode and spoken postfix spans, relation chains, fractions and function structure, adjacency, invalid types and spans, immutability and complexity limits. S.1D.3 must derive these trees from source-mapped tokens, enforce full token consumption and reject ambiguous scope; the current exact matcher, corpus, compiler, renderer and normal transcription flow are unchanged. No recognition approval or real-world accuracy improvement is claimed. Holdout remains untouched.

## Restricted mathematical parser (S.1D.3)

The standalone stem.parser.parse_expression(source) accepts an already selected mathematical expression span and returns a validated source-spanned AST, or raises ParseError (a ValueError subclass). It is not a narration recognizer and must not be called on arbitrary extracted fragments as proof of a match. All significant tokens must be consumed, and only spaces/tabs may be skipped. The AST root spans the first through last significant token. No introductory prose, trailing sentence punctuation, unknown words, repair or cross-cue assembly is performed. A terminal adjacent exclamation mark within an explicitly selected expression is factorial notation, not evidence that narration actually used a factorial.

The grammar supports relation chains, additive and multiplicative operations, unary signs, right-associative symbolic powers, spoken squared/cubed, explicitly grouped spoken exponents and selected ordinal power phrases, simple subscripts, factorials, case modifiers, explicit groups and allowlisted single-argument functions. Symbolic precedence is conventional. Implicit multiplication is restricted to an adjacent numeric literal followed by a symbolic variable or opening parenthesis, such as 3x or 2(x+1); multi-letter words and whitespace-separated products are not split or inferred. Spoken fractions mixed with other infix operations in the same scope require explicit grouping, as do compound spoken denominators. Bare spoken power/function arguments must end at a scope/relation boundary; ambiguous signs on ungrouped powers or factorials are rejected. Examples:

    x squared plus y squared equals z squared
    e raised to the power of open parenthesis i times pi close parenthesis plus one equals zero
    cosine of open parenthesis pi over 2 close parenthesis equals 0

The unscoped audiobook wording e to the i pi plus 1 equals 0, ambiguous fraction a plus b over c and cosine of pi over 2 equals 0 remain rejected. Resolving a known identity from contextual evidence is a separate dictionary integration policy, not a guess made by this parser. No mathematical truth, domain, dimensional, vector or semantic validation is implied. Input is bounded to 4,096 code points, 256 significant tokens and 24 nested parser operations, with the AST's stricter node/depth limits also applied. No arbitrary TeX, rendering, symbolic evaluation, external dependency or inference is used.

Twelve focused tests cover precedence, explicit scope, ambiguous recitations, preserved notation, full consumption, exact source spans and complexity. Existing tokenizer, AST, exact matcher, compiler, corpus approvals and transcription runtime are unchanged. S.1D.4 must connect validated structures to verified identities and specify controlled substitutions and contextual abstention. Development recognition remains unmeasured for this standalone parser; holdout remains untouched.

## Verified structural identity pilot (S.1D.4A)

The separate maintainer-only stem.hybrid module binds three explicitly authored structural rules to the exact mathematical review digests and LaTeX of Euler's identity, Pythagoras and mass-energy equivalence. It builds from the full scope-reviewed qualification dictionary, not the release compiler or legacy prototype. The existing sentence-v2 exact matcher runs first and is unchanged. New paths use the same conservative sentence selection, complete restricted-parser consumption, and exact structural keys. They do not render arbitrary parsed expressions. Stale rules or duplicate structural keys fail closed. Other representations remain exact-alias only.

Named introductions are narrowly anchored: "Euler's identity is" and "The Pythagorean theorem is" (including "is given by" or a colon). The name alone is insufficient. The exact normalized short sequence e to the i pi plus 1 equals 0 is eligible only after the named Euler introduction. This is an explicitly reviewed contextual exception, not a general exponent repair. The ambiguous sequence in ordinary narration remains rejected. Pythagorean substitutions require the named theorem introduction, the exact ordered sum of two squared symbols equal to a third squared symbol, and three distinct lowercase ASCII variables excluding e and i. No reorder, general symbol substitution, simplification or homophone inference is performed. The output preserves those variable names using a fixed safe template, not arbitrary TeX. Fixed-notation rules preserve case and use the reviewed corpus TeX. Exact legacy alias matching retains its existing case-insensitive behavior; it is not a new structural rule. Named-introduction selection and semantic conditions remain conservative lexical evidence, not proof of narrator intent or mathematical truth.

    python -m stem.qualify_hybrid --summary
    python -m stem.qualify_hybrid --observed work/stem-qualification/development-uniform-observations.json --summary
    python -m stem.qualify_hybrid --observed work/stem-qualification/development-formula_hint-observations.json --summary

The pilot must preserve the 4,110 existing synthetic cases and adds focused structural, context, notation and stale-rule tests. Reports include separate baseline/hybrid results on the same optional observations, bound policy, corpus and implementation digests. The original observation schema expects canonical representation LaTeX, so renamed Pythagorean examples are not yet supported by that observation format; the targeted unit tests check the actual substituted output. The original labeled audiobook positives do not have the new anchored Euler introduction; no recovery of those mentions is claimed. The next slice must address safe contextual span selection and observation labels for noncanonical notation before broadening structural coverage. No holdout inspection, corpus approval, production matcher or normal transcription changes. No general AST-to-LaTeX renderer, GPU or LLM requirement.

## Contextual spans and notation-aware observations (S.1D.4B)

The qualification-only hybrid pilot now accepts two additional bounded forms: a named identity followed by a complete expression and a comma-delimited where/which explanatory clause, and a complete short Euler recitation immediately followed by its explicit equivalent restatement (comma, or, e to the i pi equals negative one). The latter supplies local corroboration for the exponent scope without an identity name. It may end in a narrow comma-delimited prose continuation. The first expression alone is annotated; the alternative wording remains original narration. Both forms preserve exact source offsets. The full sentence must already pass the existing conservative candidate boundary policy. No arbitrary substring scanning, general suffix truncation, homophone guessing or cross-cue context is used. The named clause path requires an explicit anchored identity and rejects arithmetic or relation tokens in its explanatory tail. Context checks are lexical, not semantic proof.

The development sample contains three labeled Euler mentions. One includes an equivalent restatement in the same cue; the other two lack sufficient local corroboration. The new rule targets the former without assuming that the latter can be safely resolved from isolated cues. This is a development-derived rule, not held-out evidence. Real scores must be rerun locally; do not inspect holdout yet.

Hybrid qualification accepts the existing observation v1 format and a v2 format (fitbaus.stem.recognition-observations/v2). V2 adds a required latex field to each expected annotation. The expected TeX must equal the corpus representation or match the narrow distinct lowercase Pythagorean variable template (excluding e and i). Labels remain independent of matcher predictions: a missed or contextually ambiguous expression can still be labeled. The loader verifies schema, bounds, exact source spans, identity and notation allowlist, not mathematical interpretation or annotation correctness. The same exact ID/span/LaTeX metrics apply to baseline and hybrid, so rendering canonical variables when the source uses different variables counts as an error. V1 keeps canonical semantics; do not silently rewrite existing labels. Both formats retain declared, unverified provenance.

    python -m stem.qualify_hybrid --observed work/stem-qualification/development-uniform-observations.json --summary
    python -m stem.qualify_hybrid --observed work/stem-qualification/development-formula_hint-observations.json --summary

Seven additional focused tests cover equivalent restatement, named explanatory clauses, abstention, notation scoring, missed labels, invalid input and v1 compatibility. Existing 4,110 regression/context cases remain mandatory. No private audiobook text or observation files are committed; synthetic fixtures exercise the general rule. Policy and implementation hashes include the new context and label modules. No corpus approval, production integration, arbitrary expression rendering or inference. S.1D.4C expands structural coverage; S.1D.5 addresses adjacent cue context; S.1D.6 qualifies on development and untouched holdout data.

## Expanded structural coverage (S.1D.4C)

The qualification-only hybrid now includes 56 structural identity rules (53 added to the three pilot rules). Each new rule in stem.structural_rules is an explicitly authored parser-compatible expression, bound to the exact reviewed representation ID, mathematical digest and TeX. The expressions preserve operand order, variable case, relation direction and grouping; products use explicit multiplication and compound fractions use explicit grouping. This is not a general TeX parser or automatic formula conversion. Both duplicate IDs and structural collisions fail closed. All other representations remain available through the existing exact-alias path. No new renaming or context exceptions are introduced. Unsupported calculus binders, vectors, matrices, multi-argument functions, general indexed notation and other unsupported structures are deferred.

Hybrid qualification now evaluates six additional deterministic cases per structural rule: bare and introduced positive expressions, questions, negated introductions, arithmetic extensions and sentence continuations. These 336 cases are reported separately from the existing 4,110 alias regression and context challenges, and all three suites must pass for CLI success. The implementation hash includes the explicit rule module. Focused tests additionally cover spoken/symbolic variants, changed operators, signs, variable case, unsupported expressions and duplicate rule rejection. The canonical examples are authored fixtures, not independent mathematical or ASR evidence.

    python -m stem.qualify_hybrid --summary

No change to corpus approvals, original matcher, parser grammar, observation schemas or production transcription. The expansion does not permit arbitrary expression rendering. Development and untouched holdout qualification remain outstanding; S.1D.5 addresses bounded adjacent-cue recognition.

## Bounded adjacent-cue recognition (S.1D.5)

The standalone, qualification-only stem.cue_recognition.recognize_window(window, hybrid) accepts one validated pinned-contract TranscriptWindow and a built hybrid recognizer. It returns immutable WindowRecognition/CueMatch/CueSpan records containing the hashed audio identity, window bounds, hybrid policy hash, representation ID, approved/template notation, exact per-cue source slices and inclusive evidence cue indices. Offsets are Python Unicode code points relative to each original cue. Timestamps are the original whole-cue intervals, not inferred word-level timings. Joining uses only virtual spaces; the source checkpoints are never modified.

Adjacent cues within a single window can form a connected continuation run if an explicit operator, relation, power/scope marker, opening group, anchored identity introduction or comma-delimited restatement/explanatory marker links the boundary. The maximum inter-cue silence is 1,000 ms; a run may contain at most three cues, 30 seconds of audio and 3,602 characters. No joining across windows, gaps above the limit, audio revisions or profiles. The full linked run is considered as a unit; oversized runs abstain rather than allowing an incomplete prefix to produce a match. Internal terminal sentence punctuation, multiple candidate sentences, embedded line breaks, failed/ambiguous recognition or multiple matches in an assembled run also cause abstention. Unlinked cues retain the existing single-cue matcher behavior. This sacrifices recall in mixed prose/math cues and does not try to repair Whisper punctuation.

An introduction or corroborating restatement in another cue can be evidence without being part of the annotation span. Evidence indices cover the entire linked run, while source slices cover only the matched equation. Single-cue results also use the same immutable span records. No arbitrary substring extraction, word insertion, audio inference, or independent cross-cue confidence claim is made.

Eleven focused tests exercise two/three-cue equations, named introductions, corroborating restatements, substituted notation, exact offsets/timestamps, independent matches, unsafe continuations, time limits, window boundaries and invalid inputs. Existing hybrid qualification suites are unchanged. S.1D.6 must extend observation/export tooling to preserve real neighboring cues and compare exact multi-cue slices and evidence context on the original development partition, then freeze the policy before inspecting holdout. No checkpoint sampling, private narration upload, admission, rendering, production matcher or transcription runtime change is made in this slice.

## Development contextual qualification evidence (S.1D.6A)

Export the existing original development sample with complete neighboring checkpoint windows, without running recognition or inference on holdout text:

    python -m stem.context_observations --sample work/stem-qualification/development.json --name development-context.json

The command replays the original sampler using its seed, source selection and requested counts, verifies the entire original sample and checkpoint snapshot, then includes only windows containing sampled development anchors. This initial tool supports one selected checkpoint profile. All cues in selected windows are included to avoid hiding long continuation runs or window-edge context. Original timestamps, cue indices and Unicode code-point source text remain unchanged. No raw source/item IDs or predictions are exported. The original sampler reads and validates checkpoint data in both partitions to verify the snapshot; only development text is exported or scored. Keep the checkpoint store unchanged during export/scoring. The pack is private audiobook material; inspect permissions before sharing, and never commit it. Output is limited to 8 MiB and uses the existing exclusive filename writer.

Review all anchors independently of matcher predictions. The separate fitbaus.stem.context-labels/v1 object has fields schema, context_sha256, labeling_method and cases. Each case has id (the original sampled anchor ID), expected (array of annotations), exclusion_reason (null for scored anchors). An annotation has id (representation ID), latex (canonical or permitted Pythagorean variant) and spans (one to three consecutive cue-relative objects with cue_index, start, end). Score an expression only at the anchor containing its first annotated source character; supporting cues need not be sampled. Other equations starting in unselected context cues are not scored. Use expected=[] for reviewed negatives; expected=null and a nonempty exclusion_reason for unresolved cases. Every anchor must be accounted for exactly once. Labels may describe missed matches and need not satisfy the recognizer's joining policy. Longer-than-three-cue targets are outside this slice's label scope and must be disclosed as exclusions. The schema does not authenticate the reviewer or establish audio-level ground truth.

    python -m stem.context_observations --sample work/stem-qualification/development.json --context work/stem-qualification/development-context.json --labels work/stem-qualification/development-context-labels.json

Scoring re-creates the export locally and requires exact equality to the supplied context pack (including implementation and policy hashes). It compares representation ID, TeX and all cue offsets exactly, verifies predicted source slices, timestamps and evidence bounds, and counts mismatches as false positives and/or false negatives. Evidence validity is checked, not independently labeled minimal supporting context. Report separate uniform and formula-hint groups, exclusions, representation coverage, cross-cue positive counts and undefined metrics where denominators are zero. No pooled accuracy or claim of full-window coverage. The CLI produces a diagnostic report even if recognition misses targets. Seven focused tests cover deterministic replay, development isolation, exact scoring, wrong spans, exclusions, stale evidence and invalid labels. This stage does not release, admit or freeze any policy; it prepares development review. S.1D.6B must review and measure the actual context pack, resolve development defects and freeze the policy before any holdout export. No holdout scoring path is provided here.

## Referential prose refinement (S.1D.6C.1)

Development qualification produced one exact match, no false positives and four misses across five labeled expressions. The two strata remain separate; one prediction cannot establish reliable precision. This slice adds a window-level fallback only for otherwise unmatched, unlinked single cues. It recognizes explicit equation/expression references followed by a bounded explanatory clause, a named Pythagorean theorem in adjacent right-triangle context with an explicit recital lead-in and explanatory tail, and narrowly framed meaning/interpretation/significance questions about an explicitly referenced equation. All selected expression text must pass the existing verified structural resolver; the Euler shorthand exception remains restricted to a named reference (including Euler's formula in an interpretation question). The question path does not admit truth questions or arbitrary question fragments. Context-only evidence may extend at most four consecutive cues (including the anchor), 30 seconds and one second between cues. Equation annotations still use at most three cues, with this new fallback annotating exactly one. No linked-run salvage, arbitrary substring scanning, unnamed Euler shorthand, general substitution or audio inference. Two less-corroborated Euler misses remain intentionally unresolved. These rules are development-derived, not independent evidence.

Re-run the same original evidence and labels after implementation changes:

    python -m stem.context_observations --sample work/stem-qualification/development.json --context work/stem-qualification/development-context.json --labels work/stem-qualification/development-context-labels.json --requalify

The explicit requalification flag permits only old implementation/policy hashes and their derived context digest to differ. The original context digest is checked, labels bind that original context, and every source window, cue, sample anchor and snapshot must exactly match the current replay. Reports distinguish the labeled context/implementation/policy from the evaluated context/implementation/policy. No relabeling or editing prior evidence is required. Existing strict scoring remains default. The full single-cue regression, context and structural suites are replayed through the window recognizer in addition to focused prose, negative and requalification tests. No private audiobook excerpts are committed. Real development scores, cross-cue positive coverage, diverse books and policy freeze remain outstanding. Holdout is untouched; recognition and release remain unqualified.

## Expanded development sampling (S.1D.6C.2)

The first 200 anchors contained five reviewed positives and no multi-cue positives; contextual refinement recovered three of the five. Before freezing, broaden development evidence without using matcher predictions to select candidates. The expansion sampler keeps the original seed-42 window partition, does not open holdout checkpoint files, excludes original sampled anchors by book/window/cue regardless of profile, and selects deterministic hash-ranked anchors per book. Three mutually exclusive priority strata are boundary_hint (lexical mathematical continuation near an actual cue boundary), hard_negative_hint (formula-related language with a question/negation/conditional marker), and equation_hint (relation plus mathematical markers or multiple apparent atoms). These are lexical sampling hints, not labels or recognizer admission rules. Some are false leads and some real expressions will be missed. Default per-book quotas: 60 equation, 40 boundary, 30 hard-negative; no replacement or silent quota filling. Counts expose shortages. The boundary sampling gap is 1.5 seconds, deliberately broader than the recognizer's one-second limit. Full development windows provide context; prior unsampled cues may already have been seen during earlier review. This is development evidence, not blind evaluation.

    python -m stem.development_expansion --inventory
    python -m stem.development_expansion --name development-expanded.json

The default prior sample is work/stem-qualification/development.json. The tool scans all compatible cached books unless --book is supplied (repeat exact book cache keys); one profile per book is required, select --profile-key if necessary. Review inventory first; choose relevant STEM books rather than unrelated material. Use --equations, --boundaries and --hard-negatives to adjust per-book quotas; total requested anchors <= 1,000, output <= 8 MiB, scans <= 20,000 checkpoint filenames. The inventory exports no narration. Export includes only selected development windows, no predictions, and binds exact development checkpoint hashes, selection, previous sample digest and implementation/policy. Do not commit private exports. Further books require already-transcribed checkpoints; sampling cannot create new subject matter or real positive split equations.

Use the existing context-labels/v1 schema, label every anchor independently of predictions, preserve exact notation and original per-cue offsets, and explicitly exclude uncertain/out-of-label-scope cases. An expression is scored only at its first annotated cue. Store labels separately:

    python -m stem.development_expansion --context work/stem-qualification/development-expanded.json --labels work/stem-qualification/development-expanded-labels.json

The evaluator reconstructs the same selection and requires exact source evidence; --requalify permits only policy/implementation digest drift with unchanged source evidence. It compares isolated-cue hybrid recognition against full contextual window recognition on identical labels, separately by stratum. Identity-only and identity-plus-notation overlap counts are diagnostic (ignore span correctness); exact identity, notation and span scoring remains authoritative. Cross-cue expected, actual and exact true-positive counts separate assembly from single-cue recognition, and the isolated-cue comparison helps quantify contextual effects but does not causally isolate every fallback. No holdout access, runtime activation, corpus approval or release qualification. Target at least 100 independently reviewed positives across books/disciplines with genuine cross-cue positives before freezing; not a guaranteed result of these quotas.

## Corpus acquisition

    python -m stem.acquire work/stem-candidates

This explicit online command captures a Wikidata P2534 query response with its exact query and SHA-256 in a content-addressed directory. Results are candidate-only and are never admitted automatically. Wikidata structured data is CC0. Review and author aliases for selected formulas before adding entries. Other sources in corpus/sources.json are not yet approved for redistribution. Do not commit raw datasets or private narration. Keep external source snapshots pinned and record licenses, attribution and per-entry provenance before expanding the admitted source policy.

If Wikidata responds with HTTP 429 or 503, the acquisition command respects Retry-After and uses bounded retries (at most three attempts and 120 seconds of total retry sleep). Longer requested cooldowns stop the command rather than retrying prematurely. If no Retry-After is provided, the fallback delay starts at 60 seconds. Do not repeatedly restart the command while throttled.

Alternatively, open the [Wikidata Query Service](https://query.wikidata.org/) after the cooldown, run the query below, and download the results using **JSON file (verbose)**, which retains the SPARQL results bindings. Online and local snapshots are bounded to 128 MiB; this is an offline workstation acquisition limit, not a runtime dictionary or transcript limit.

    SELECT DISTINCT ?item ?itemLabel ?formula WHERE {
      ?item wdt:P2534 ?formula.
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
    } ORDER BY ?item ?formula

Then import the local export without any network request:

    python -m stem.acquire work/stem-candidates --from-json path/to/results.json

Local exports are marked as such, with no assertion about the exact query executed. Reimporting identical snapshot bytes reuses an existing consistent snapshot. Neither online nor offline acquisition automatically admits formulas into the curated dictionary.

## Offline corpus analysis (S.0B)

    python -m stem.analyze work/stem-candidates/<snapshot-sha256> --output work/stem-analysis/<snapshot-sha256>

Use a new output directory for each report. The analyzer verifies the source manifest, checksum and row count before producing analysis.json and analysis.md. It counts exact formula and binding duplicates, entity and normalized-label multiplicity, lexical screen outcomes, command frequencies, heuristic complexity and relevance, and the UTF-8 size of distinct formulas. No formula strings are normalized in ways that might change meaning. Example lists are bounded. Results are deterministic and the snapshot is never modified. No network, GPU, LLM or third-party package is used.

Wikidata formulas are candidates, not spoken aliases. Lexical acceptance is not proof of correct mathematics or safe rendering. Label collisions are review signals, not verified spoken ambiguity. Raw string sizes are not a compiled database estimate. No automatic admission is performed.

## MathML conversion (S.0C)

    python -m stem.convert work/stem-candidates/<snapshot-sha256> --output work/stem-conversion/<snapshot-sha256>

The first full Wikidata snapshot contained 113,049 MathML rows and no annotation elements, according to the operator's preliminary inventory. This explicit offline command verifies the snapshot and writes conversion.json and candidates.jsonl. Each candidate retains the source snapshot digest, source formula digest, row index, entity and converter version. Nothing is admitted to the runtime dictionary.

The initial converter handles simple identifiers, numbers, selected operators and Greek symbols, presentation wrappers, fractions, superscripts, subscripts, combined scripts and square roots. XML parsing rejects declarations, DTDs, foreign namespaces, excessive depth, node counts and document size. Unsupported attributes, tokens and structures fail closed. Matrices, text, spacing elements, under/over notation, nth roots, styled identifiers and additional symbols are deferred. Presentation wrapper styles supported by the converter may be discarded; output is not promised to reproduce exact typography. The existing restricted LaTeX screen remains in force. Conversion does not prove mathematical equivalence, safety of a future renderer, or suitability as a spoken alias.

The report inventories parsed MathML elements and separates original representation from conversion outcomes, including explicit rejection reasons. The original corpus remains immutable. Reports are local work artifacts. No GPU, network, or external package is required.

## Named corpus prioritization (S.0D)

    python -m stem.prioritize work/stem-candidates/<snapshot-sha256> --output work/stem-priority/<snapshot-sha256>

This stage reads the verified original snapshot, not the potentially stale conversion export. It classifies every source row by label, then runs the pinned-in-code current converter only on potentially named records. A label containing a multi-letter word is considered potentially named, numeric labels without letters are deferred, unresolved Q/P identifiers and symbolic/uncertain labels are deferred, and property entities are separate. These are review priorities, not semantic judgments. The heuristic may miss useful single-letter or non-word labels or include named numbers.

The new output directory contains named.jsonl (screened candidates with review flags), rejected-named.jsonl (every named conversion failure, with its reason), deferred.jsonl (source row references for all other records), prioritization.json (counts, converter version and ranked rejection reasons) and prioritization.md (human-readable summary). Every source row belongs to exactly one partition. Original formulas remain in the immutable source snapshot; source digest, formula digest and row index retain provenance. Exact LaTeX duplicates are flagged but never silently merged. Name and entity collision flags cover screened named candidates only. No source formula or alias is admitted, and no GPU, model, network or third-party dependency is required. A new output directory is required after converter upgrades.

## Prioritized MathML expansion (S.0E.1)

Converter mathml-subset-v2 adds explicit ASCII identifier style mappings (including upright, bold, blackboard bold and script where supported), additional Greek symbols, operators and named functions. Unknown styles and metadata remain rejected. The lexical allowlist has been extended only for explicit commands emitted by the converter; this is still not a renderer security boundary. Complex tables, under/over notation, arbitrary text and spacing remain deferred. Existing candidates must be regenerated after converter changes.

    python -m stem.prioritize work/stem-candidates/<snapshot-sha256> --output work/stem-priority/wikidata-v2
    python -m stem.diagnose work/stem-candidates/<snapshot-sha256> --output work/stem-priority/wikidata-v2/diagnostics.json

Diagnostics inventories bounded attribute and token value frequencies across parsed, rejected named MathML records. Counts describe all encountered values in those rows, not exclusively the offending value. The first-rejection summary remains distinct. The report is deterministic, offline, and review-only. A new output path is required.

## Structural MathML expansion (S.0E.2)

Converter mathml-subset-v3 supports common explicit delimiters, set symbols, MathJax atom classes, ASCII operator names, bounded plain mathematical text, selected spacing widths, simple indexed roots, known limit operators and selected accents. Explicit function application is accepted only between an identifier and an opening parenthesis. Operator spacing overrides are approximated by default TeX spacing for the observed allowlisted values; mathematical typography is not pixel-equivalent. Unsupported tables, styled Unicode and other unknown constructs remain rejected. Source rows containing Unicode replacement characters are rejected before conversion, including XML character references, and diagnostics report their row count separately. Never infer the missing characters. The original snapshot is unchanged and all candidates remain review-only.

    python -m stem.prioritize work/stem-candidates/<snapshot-sha256> --output work/stem-priority/wikidata-v3
    python -m stem.diagnose work/stem-candidates/<snapshot-sha256> --output work/stem-priority/wikidata-v3/diagnostics.json

## Original Wikidata TeX recovery (S.0E.3)

    python -m stem.recover work/stem-candidates/<snapshot-sha256> --output work/stem-original-tex/wikidata --max-batches 2
    python -m stem.recover work/stem-candidates/<snapshot-sha256> --output work/stem-original-tex/wikidata

Unlike the SPARQL MathML export, the Wikidata entity API exposes original P2534 mathematical string values. This explicit online stage uses the verified snapshot only to select distinct potentially named entity IDs. It retrieves current claims and entity revision IDs, not historical claims from the acquisition date. It does not assert a one-to-one match between original snapshot rows and current statements. Deprecated and non-value statements are counted but excluded from candidate exports; preferred and normal statements remain separate. Source labels are from the original snapshot.

Requests are sequential, in fixed batches of up to 25 IDs with a one-second minimum delay before each request, a bounded response size, maxlag and bounded retry handling for HTTP 429/503 and API maxlag. Completed raw JSON responses are retained with their request IDs and SHA-256 in atomic batch checkpoints. Rerun the same command and output directory to resume; --max-batches limits newly fetched batches, not cached ones. Use one process per output directory. A mismatched plan or damaged checkpoint fails closed. Partial reports explicitly mark complete=false; a stopped run may leave the previous report in place until resumed.

The output includes plan.json, batches/, original-tex.jsonl and recovery.json. Each candidate records the statement ID, entity revision, rank, exact formula, source snapshot digest and response digest. Original TeX is retained even when it fails the current lexical screen; empty, oversized or replacement-character values are deferred and remain in raw checkpoints. Nothing is admitted or rendered. The original snapshot and MathML exports remain unchanged. Do not commit the downloaded corpus. No GPU or additional package is required.

## Maintainer renderer qualification (S.0F.1)

Research: MathJax 4.1.3 and its matching New Computer Modern font are selected for offline SVG typesetting; resvg-js 2.6.2 rasterizes sanitized SVG into transparent PNG. See https://docs.mathjax.org/en/v4.0/server/components.html, https://docs.mathjax.org/en/latest/web/convert.html, https://docs.mathjax.org/en/latest/options/input/tex.html and https://github.com/thx/resvg-js. MathJax's optional Speech Rule Engine is a possible future deterministic alias seed, not enabled here.

The renderer is a maintainer tool, not an application installation prerequisite. Direct npm versions are exact; the initial dependency lockfile must be reviewed and committed before release qualification. The Windows smoke workflow uploads its generated lockfile for review. Until then, dependency resolution is not fully reproducible.

    npm --prefix stem/renderer install --ignore-scripts --no-audit --no-fund
    python -m stem.renderer_smoke
    python -m stem.qualify_render work/stem-original-tex/wikidata --output work/stem-render/pilot --limit 100
    python -m stem.qualify_render work/stem-original-tex/wikidata --output work/stem-render/wikidata

The input is a completed recovery directory. The tool checks formula digests and statement counts, deduplicates exact TeX, uses a conservative explicit command and environment allowlist, loads only selected MathJax packages with no dynamic TeX extension requests, and rejects unknown glyph text, unsafe SVG tags and attributes, and styling-dependent constructs. SVG paths are normalized to white on transparent background for the dark bike UI. Separate bounded subprocess batches render SVG then PNG; timed-out batches split to isolate single formulas. Node heap limits are not a full OS sandbox. Use a restricted, network-isolated maintainer environment for final qualification; installation itself requires npm access. Rendering success does not establish mathematical fidelity. The worker and SVG policy require live qualification before being considered safe for any public input.

The report includes formula and dependency-lock digests, outcomes and completeness, results.jsonl links candidates to source statements, assets/ is content-addressed, and gallery.html shows a deterministic sample of up to 100 successful PNG renders. Use a new output directory for each run. Nothing is admitted to the dictionary. Only approved, versioned dictionary records and assets should be distributed, with license notices; end users must not acquire or render the corpus. No runtime or APK changes.

## Integration sequence

1. Expand the curated corpus, qualify source rights, analyze collisions and measure false positives.
2. Add bounded recognition across cue boundaries, validated typesetting, cached assets and independently versioned enrichment checkpoints.
3. Add a per-book STEM option, disabled by default, and enrich from retained raw GPU windows without invalidating transcription checkpoints.
4. Negotiate an optional versioned annotation and asset import contract with FitBaus Transcriber. Preserve the existing atomic publication, identity and storage quotas.
5. Display prepared assets in FitBaus Trainer with original narration fallback and no runtime corpus or TeX engine.

This first slice intentionally does not change the existing import protocol, workbench UI or playback behavior.

## Explicit spoken mathematical notation (S.2A)

This path recognizes complete, explicitly spoken mathematical expressions without requiring a named identity, curated corpus, LLM or GPU. It reuses the source-mapped tokenizer, typed AST and restricted parser with an opt-in juxtaposition profile for expressions such as `x squared plus three x minus two`. The legacy parser and identity recognizer retain their original admission rules. A narrowly anchored conventional mass-energy recitation accepts spaced or joined M C, square/squared and Unicode superscript 2, normalizing that conventional formula to E, m and c. It does not globally reinterpret the word square or split arbitrary words into variables. Other variable casing is preserved as transcribed; explicit case modifiers remain supported.

Use `from stem.explicit_notation import recognize_explicit` and pass a single candidate phrase. The result contains the exact original source slice, outer Python code-point offsets, typed AST with spans relative to that slice, and rule ID. `key()` returns the structural expression key, not a rendered equation. Unmatched or ambiguous phrases return None. The recognizer accepts a single terminal period and horizontal whitespace but does not scan prose substrings or join transcript cues yet. An explicit operator, relation, power, subscript, function or factorial marker is required; isolated symbols, numbers and bare juxtaposition do not qualify. Existing ambiguity checks for exponent, denominator, function and sign scope remain. No algebraic simplification, truth checking, theorem completion or transcript rewriting occurs. Input and tree complexity limits are inherited from the parser. Tests are part of core CI (test_explicit_notation.py), independently of the dormant STEM research suite.

S.2B will serialize the validated AST into restricted LaTeX. S.2C will find expressions within narration and across cues while retaining exact source offsets. Rendering, delivery and bike integration remain later phases. No production runtime or ebook illustration changes in S.2A.


## Explicit AST to LaTeX (S.2B)

Call result.latex() on a successful recognize_explicit() result, or to_latex(tree, source) in stem.notation_latex. The serializer validates the typed tree against its original source before traversing it and emits only fixed mathematical tokens and validated symbol/number values. It preserves operand order, case, precedence, explicit groups, relation chains, powers, subscripts, fractions, factorials and supported elementary functions. Structural grouping for fractions, roots, and exponents is expressed by TeX argument braces rather than redundant printed parentheses. Explicit multiplication is typeset as \times or \cdot; admitted juxtaposition remains juxtaposition (E=mc^{2}). Greek commands are fixed mappings; uppercase Greek letters without distinct conventional TeX glyphs use upright Latin lookalikes, and omicron uses o. The expression tree preserves their original identities.

No raw source text is interpolated into TeX. Output passes the existing restricted lexical LaTeX validator (512 characters, brace depth at most 16, allowlisted commands); invalid or oversized output raises ValueError. This is not a renderer sandbox or proof of mathematical correctness. Recognition remains separate: a valid recognized expression may exceed the typesetting budget. No equation evaluation, simplification, inferred identities, rendering, transcript mutation, or new dependencies. Exact source offsets and AST are unchanged. Core CI covers common recitations, precedence, grouping, all Greek symbols, invalid trees and output bounds. S.2C is next: source-mapped phrase recognition within narration and bounded cross-cue assembly.

## Explicit notation within narration (S.2C)

Use `stem.notation_narration.recognize_narration(text)` for exact nonoverlapping code-point spans with generated LaTeX, or `recognize_window(window)` for validated transcript windows. Neither API mutates the transcription. The scanner consumes maximal contiguous mathematical token runs using the existing tokenizer, explicit recognizer and bounded LaTeX serializer. It does not search arbitrary shorter substrings of failed runs, infer equations from named concepts, or rewrite prose. For example, “Einstein's equation E Equals M C Square is famous” produces only the exact equation span, and “consider x squared plus three x minus two” produces the full polynomial span. Ordinary prose, malformed runs, and ambiguous fraction/exponent/function scopes are conservatively rejected. This is a bounded heuristic, not a guarantee against every linguistic ambiguity.

Cross-cue assembly admits lexical continuation at adjacent edges (including split operators and the narrow mass-energy recitation). Linked runs are limited to three cues, one second gap, 30 seconds overall and 3602 characters. Sentence-terminal punctuation before a continuation or a limit violation suppresses the linked run rather than admitting a partial equation. Unlinked cues remain independent. Each annotation records exact original per-cue character slices and original cue intervals; no invented word timestamps. Whitespace outside projected math slices is untouched. No joining across transcript windows. The policy is deliberately conservative: some unsupported or overlong expressions and unrelated math in an invalid linked run may be withheld. Core CI tests cover inline prose, multiple expressions, Unicode offsets, split recitations, timing boundaries, rejected ambiguous runs and repeatability. No production enrichment, renderer, server delivery, or bike display is enabled yet. S.2D is next: offline rendering and revision-bound timestamped annotation artifacts.

## Offline notation rendering and revision-bound annotations (S.2D)

Prepare a local candidate from complete retained Heavy Transcriber checkpoints. No ebook, audio decode, ASR, network service or LLM is needed. Use core CI to validate the canonical package and install Node.js 24 dependencies for transcriber/stem/delivery_renderer, and pinned requirements-delivery.txt.

    python -m stem.notation_artifact --source-id SOURCE --item-id ITEM --audio-revision SHA256 --duration-ms MILLISECONDS

Use the exact source/item/revision/duration of the retained transcript. The default profile is the existing large-v3 auto-language profile; pass --profile explicitly for other supported language profiles. --work-dir selects the checkpoint and artifact root. Only complete ordered coverage is accepted. Original windows are read without alteration. No publication is performed.

The new candidate schema fitbaus.notation-annotation-candidate/v1 binds the same canonical newline-delimited transcript SHA-256 used by EPUB enrichment, source/item/audio revision, profile, duration, per-window canonical hashes, exact per-cue code-point spans and original cue timestamps. Each successful annotation references a content-addressed normalized PNG. Repeated LaTeX is rendered once per candidate, identical PNG payloads are deduplicated, and rejected renders leave original narration untouched. The independent notation catalogue does not claim ebook provenance or enter the EPUB illustration carousel. Recognition and rendering policy versions, worker digest and installed npm lockfile digest are retained. Transitive dependency lockfile is not yet committed; reproducible deployment qualification remains pending.

The delivery renderer typesets restricted TeX in bounded 16-formula batches using the already installed MathJax and resvg dependencies. Generated SVG passes the existing delivery SVG validator, then glyph colors are set to #F5F5F5 with transparent backgrounds. PNGs pass the existing isolated raster normalization and structural validation (1024x600, 1 MiB per asset). Limits: 2048 recognized occurrences, 16 MiB unique normalized PNGs, 32 MiB transcript and artifact, 100000 cues; exceeding a budget aborts before publishing an artifact. The local notation store uses the existing atomic content-addressed storage and independent store quotas. Output is work/notation/<artifact_id>.json. Renderer failures may withhold an expression; systemic worker/identity failures abort the candidate. Cue times are not word-level timestamps. All qualification flags remain false. Core CI includes a real renderer test plus source binding, deduplication, fallback and budget tests. S.2E is server admission/retrieval and bike presentation; S.2F is physical qualification.

## Authenticated notation transfer (S.2E.2)

After preparing the local notation artifact, stage it on a server supporting stage-notation:

    python -m stem.notation_publish CANDIDATE_SHA256 --abs-url https://your-audiobookshelf --ssh-host vega --remote-dir /home/vega/dev/project/fitbaus-transcriber

The existing FITBAUS_ABS_URL, FITBAUS_SSH_HOST and FITBAUS_REMOTE_DIR environment variables can supply those options. The interactive publisher shares the Workbench login prompt: username and hidden password by default, or an API key/access token. It checks the configured source and profile and revalidates the current audiobook manifest through the authenticated session (with token refresh if needed). Plain HTTP requires explicit confirmation. Use --token-stdin with a single credential line in a noninteractive session; that path does not require --abs-url. Passwords are never transmitted to the SSH importer or saved by the CLI. The command verifies the content-addressed candidate and complete retained checkpoint digests before transmitting the unchanged canonical JSON, with the credential only in SSH stdin. It verifies candidate ID, parent job ID, audio revision, annotation count and qualification flags in the acknowledgement. No GPU inference, rendering or automatic transcript reimport occurs. The server must already contain the matching imported transcript. A repeated stage is safe; mismatched local checkpoints or a stale server revision fail closed. This CLI does not yet integrate with the Workbench browser; bike playback is S.2E.3.

## S.2F rendering fidelity correction

Real-book review exposed MathJax 4 inline line breaking: a single formula can yield multiple SVG elements and the former worker selected the first, silently truncating equations. Disable inline breaks and require exactly one SVG per expression. Real-render regression tests verify distinct equation PNGs, including equalities with the same left operand, and expected relative widths for multi-term expressions. If distinct LaTeX expressions nevertheless produce identical normalized PNGs, withhold every occurrence of those expressions and report ambiguous_png_identity (even potentially legitimate equivalent typesetting is conservatively withheld). Repeated identical LaTeX still deduplicates. Local publication rejects ambiguous image identities and the known obsolete worker digest observed during Measurement qualification. Regenerate any prior notation candidate; do not stage the defective candidate. No changes to recognition, EPUB visuals or the server wire contract. Physical qualification remains pending.

## Fundamental named notation (S.2G.1)

The explicit recognizer now accepts isolated Greek names and glyphs, explicit case, h-bar, numeric coefficients before named symbols, and a narrowly bounded coefficient-pi-radius product. The narration scanner additionally requires explicit symbol context for ambiguous Greek names, and rejects common English/product-name collisions. Bare infinity, ordinary single Latin letters, bare numbers and general juxtaposition remain excluded. No homophone guessing or inference. Policy versions are explicit-notation-v2 and explicit-narration-v2; the serializer is unchanged. Requires compatible server and bike policy admission before publishing regenerated candidates.

## Elementary expression expansion (S.2G.2)

Explicit notation adds single/double/triple primes on symbols and subscripts, signed scalar exponents, approximate and identical relations, absolute value, fourth through tenth and named nth roots, numeric degrees, and squared/cubed sine, cosine and tangent. The expanded tokenizer is opt-in for explicit notation; the research parser retains its original lexical behavior. Unscoped compound function arguments and signed compound exponents remain rejected. Spoken degrees in narration require nearby angular context or an explicit relation and reject common temperature wording. Original cue text and offsets remain unchanged. Policy tuple: explicit-notation-v3, explicit-ast-latex-v2, explicit-narration-v3. Existing candidates are unaffected until a new candidate is generated and staged. Multiword numbers and fractions are deferred to S.2G.3.

Hyphenated spoken powers (including ASCII, Unicode hyphen and nonbreaking hyphen), such as A-Squared and C-Cubed, retain the original hyphen and source offsets in annotation metadata. Only a contiguous mathematical symbol followed by a complete squared/cubed word qualifies; subtraction remains unchanged.

## Spoken numerical expressions (S.2G.3)

Explicit notation normalizes bounded English cardinal numbers through trillions, hyphenated tens, digit-by-digit decimals, comma-grouped numeric literals, and simple named fractions with exact original source spans. Bare numbers and decimals still need an explicit mathematical marker; standalone fractions in narration need explicit fraction/ratio context. Invalid number runs are indivisible and rejected, including incomplete decimals, malformed grouping, mixed fractions, invalid scales, and ambiguous digit sequences. Cross-cue numerical continuations use the existing cue, gap and window limits; no joining across transcript windows. The research tokenizer/parser remains unchanged by the opt-in normalizer. Policy tuple: explicit-notation-v4, explicit-ast-latex-v3, explicit-narration-v4. Mixed numbers, percentages, unsupported units and ambiguous numerical phrases remain text; no inference or transcript rewriting.

## Expression completeness hardening (S.2G.4A.1)

Fractional coefficients participate in implicit multiplication, with exact source spans; fraction powers display an explicitly delimited base. Compact products are limited to two conventional variable letters following a contiguous numeric literal or an equation-bound named fraction; common units and prose collisions are excluded. Unknown attached words are rejected atomically. Unimplemented grouping/differential prefixes and compact products followed by comma-separated trigonometric continuations are withheld rather than silently dropping operators. A one-window lookahead detects immediately restarted spoken exponents at cue boundaries; it only suppresses the preceding affected annotation, never joins across windows or repairs the transcript. No change to cue/asset limits, source digests or wire schema. Policy tuple: explicit-notation-v5 / explicit-ast-latex-v4 / explicit-narration-v5. Scope/function/differential grammar remains deferred; do not stage before requalification.

## Mathematical scope (S.2G.4A.2)

The explicit parser accepts spoken quantity groups with an explicit end-quantity marker, or a narrowly scoped two-scalar spoken plus/minus group ending at a relation, closing delimiter, cue-run end or squared/cubed marker. Arbitrary unclosed compound groups and ambiguous hyphen chains remain rejected. Spoken exponents support named fractions, signed ordinal exponents, digit ordinals through tenth, symbolic nth/mth/kth, and a scalar numerator over scalar denominator with explicit trailing power. A trailing power closes the exponent before subsequent arithmetic; without it the existing conservative boundary rules remain. Indexed roots with explicit of accept a single powered scalar at a complete argument boundary. Original source offsets, legacy parser behavior, size limits and wire schema remain intact. New policy tuple: explicit-notation-v6 / explicit-ast-latex-v5 / explicit-narration-v6. Trigonometric composition, differential operators and further scope ambiguity remain deferred.

## Function composition (S.2G.4A.3)

Bounded trigonometric factors may follow a coefficient or variable product. A punctuation bridge accepts the narrow equation-context pattern of a compact numeric two-variable factor followed by comma, trigonometric function, optional comma and explicit case-qualified angle symbol. The commas remain in source spans; no global punctuation removal. Numeric degree arguments are supported inside trigonometric calls, including the context-specific approximation wording `is about` after such an angular argument. Spoken differential calls (`d of`, `differential of`) preserve the operator and use an explicitly grouped argument or an unambiguous product ending at a relation or expression boundary. Unclosed additive differential arguments and ambiguous variable hyphens remain text. Bare shorthand `d of x` without an equation or group remains excluded. No cross-window joins or transcript modifications. Policy tuple: explicit-notation-v7 / explicit-ast-latex-v6 / explicit-narration-v7. Compact differential quantities and delta conventions remain S.2G.4A.4.

## Calculus quantities (S.2G.4A.4)

The explicit lexer recognizes a bounded allowlist of compact d-prefixed differentials and delta followed by one Latin variable, keeping the prefix and variable in a typed call rather than unrelated multiplicative factors. Compact differentials require an equation containing multiple calculus quantities or an explicit differential call; isolated d-prefixed abbreviations and unit-like literals are not admitted. The serializer groups the whole quantity when powered, so dL squared becomes (dL)^2 rather than d L^2. Delta case is preserved for glyphs and explicit modifiers; unqualified spoken delta retains the existing lowercase default, never inferred uppercase. Bare delta-variable products without a mathematical marker remain text. Ambiguous hyphen chains, differential sums without clear scope, and general integral grammar are not inferred. Exact source offsets and delivery contract remain unchanged. Policy tuple: explicit-notation-v8 / explicit-ast-latex-v7 / explicit-narration-v8. Requalification is required before staging.

## Narration precision hardening (S.2G.5A)

Suppress annotation runs abutting unresolved spoken delimiters (including plural parentheses), a named asterisk factor, or a comma-separated compact differential at the end of a differential equation. Article-led trigonometric phrases with `of` and no explicit arithmetic or relation remain narration. Neighboring cue inspection suppresses unresolved arithmetic/group continuations; bounded previous/next window context is used only for withholding, never cross-window joining or changing source text. Keep the explicit parser and serializer unchanged. Policy tuple: explicit-notation-v8 / explicit-ast-latex-v7 / explicit-narration-v9. These are conservative exclusions, not a general mathematical truth checker. Requalify before staging.

Deferred playback UX: book-level STEM relevance confidence may set the initial STEM treatment preference (high confidence on, very low confidence off), while an explicit user choice always takes precedence. No classifier or default change in this phase.

## Bounded mathematical additions (S.2G.5B)

The explicit grammar accepts two bounded spoken quantities linked by explicit multiplication, and paired squared/cubed variable terms within a quantity at a clear boundary. Unclosed arbitrary compound quantities remain rejected. Balanced plural spoken parentheses, Newton dot/double-dot notation, explicit zeroth/0th ordinal powers, an explicitly named asterisk in a mathematical expression and bounded exponential function arguments are admitted. Literal multiplication asterisks retain their existing meaning. All previous narration precision guards remain in force for incomplete expressions. Policy tuple: explicit-notation-v9 / explicit-ast-latex-v8 / explicit-narration-v10. General integral grammar and arbitrary scope inference remain deferred; full-book requalification required.


## S.2G.7A.2: Canonical recognition migration

Production recognition, including the strict research parser and LaTeX allowlist, is now imported from the pinned Transcriber revision `d351de633a17aaad320a6aa210adf8c34867f102`. Legacy module names resolve to the actual canonical modules rather than copied implementations; dictionary data and qualification-only logic remain local. Setup and each CI suite provision the same pinned checkout. Research implementation digests now bind actual canonical engine source in addition to local compatibility and research files. Previously exported development evidence retains its original hashes; use the existing explicit requalification workflow only when source evidence is unchanged.

No mathematical rules, policy versions, renderer, artifact schema or publication behavior are changed. To qualify full-book parity, regenerate the Measurement candidate from the original retained checkpoint identity and identical renderer dependency identity. Expected candidate ID: `637e8907feabd0eb1d509d692821a18b7492f90e06416f39ca07faf0397f4a17` (678 annotations, 411 unique PNGs). Different renderer lock or worker digests must be investigated separately from recognition parity. No retranscription or staging is needed for this check. Do not report parity until the local result is observed.


## S.2G.7B.2: Canonical renderer migration

The notation renderer now resolves to the actual canonical module from pinned Transcriber revision `13c256119aba471b902175bb829876a2656fa86c`. The identical local notation worker is removed. Common SVG validation, PNG structural validation and raster normalization/worker are shared with EPUB delivery; the EPUB-specific MathML preflight and white-background worker remain local and unchanged. Core CI provisions the shared notation worker's npm dependencies in the ignored upstream directory and retains the independent local EPUB dependency installation. No worker is copied or modified in the pinned checkout. Separate npm installations avoid cross-directory resolution or platform-dependent symlinks; disk usage can be higher. Existing public CLI, annotation format, renderer policy, and worker bytes are unchanged. The generated lockfile identity may differ if dependency resolution changes; transitive dependency locking and full-book cross-platform parity remain outstanding. The existing Measurement candidate can be regenerated from retained checkpoints using the same identity, without retranscription or publication. No automatic enrichment is enabled by this migration.


## S.2I.0A: Production-recognizer failure inventory

This read-only offline workflow inventories the canonical explicit narration recognizer, not the older dictionary/hybrid research matcher. It runs on retained heavy checkpoints or an exact retained VEGA live/prepared scope exported by a local administrator. No ASR, model invocation, renderer, server changes or credential access. The current Heavy pin has the same recognition/LaTeX/narration policy tuple as deployed S.2H. It binds actual source hashes, exact scope, canonical window digests, seed and sampled cue positions. A 30-minute block split by audio identity (not profile) reserves approximately a quarter of the retained timeline for holdout. Development windows directly adjacent to a retained holdout window are excluded so the canonical neighbor inspection and review context cannot leak holdout text. Holdout evaluation is a separate future step. Gaps are never filled or interpreted as known coverage. The inventory reports retained windows and scanned development windows separately, and refuses mixed identity, noncanonical coverage and excessive input. Catalog titles are not assumed or retrieved.

On TITAN, provision the pinned shared recognizer with the existing CI setup, then inventory checkpoint metadata:

```powershell
py -3.12 -m stem.sample_checkpoints --inventory
py -3.12 -m stem.failure_inventory --book <exact-book-key> --profile-key <exact-profile-key> --name measurement-baseline
```


For VEGA-only narration, use the standalone exporter from the Heavy repository root on TITAN. It reads only the retained SQLite job or prepared-window rows from the running container, using a read-only connection and a consistent per-database snapshot. The explicit export is sensitive audiobook text; keep it inside ignored work/, do not attach or commit it to the repository. Inventory emits metadata only. No access token is needed because this is local administrator access to the existing data volume, not an HTTP API. Use the audiobook's item ID to identify the exact scope (for example from Audiobookshelf's item URL), and select the profile/parent matching the narration being heard. It does not infer which stored cohort the bike selected.

```powershell
Get-Content -Raw .\tools\export_retained_transcripts.py | ssh vega "cd ~/dev/project/fitbaus-transcriber && docker compose exec -T transcriber python - --inventory"
$scope = '<exact-scope-id>'
New-Item -ItemType Directory -Force .\work\stem-qualification | Out-Null
Get-Content -Raw .\tools\export_retained_transcripts.py | ssh vega "cd ~/dev/project/fitbaus-transcriber && docker compose exec -T transcriber python - --scope $scope" | Set-Content -Encoding UTF8 .\work\stem-qualification\elegant-source.json
py -3.12 -m stem.failure_inventory --vega-export .\work\stem-qualification\elegant-source.json --name elegant-baseline --incident
```


Check SSH exit status and the generated JSON. The report writes exclusive JSON and escaped, self-contained HTML files under work/stem-qualification (open the HTML locally). Independent hint patterns include function application, operators, named symbols, calculus and older formula hints; they are intentionally permissive. Uniform anchors and four discovery queues (hint without match, hint with symbol-only matches, hint with an expression, other recognized) use deterministic bounded sampling; a cue selected by multiple queues is stored once with all memberships. Each case contains the exact anchor and up to two nearby cues each side plus actual canonical recognizer spans and LaTeX for annotations touching the anchor. A cross-cue expression counts once at the window level, while cue-level categories can count multiple touched cues. None of these categories is a correctness label. The JSON expected field remains null pending independent review. The HTML exposes baseline outputs for development only; it is not a blind labeling UI. Do not use discovery queues to estimate population precision or recall. S.2I.0B must implement independent labels, scoring, and holdout handling. No runtime grammar or policy changes; no accuracy claim until labels and actual local results exist.

For the reported incident book, `--incident` explicitly marks all retained windows development-only. Never use any profile of that audiobook as blind holdout after this review. Use ordinary partitioned mode for other books; do not tune the partition seed after inspecting results. The sample report stores queue membership and exact baseline spans, not mathematical ground truth.

### S.2I.0A regression investigation before grammar work

The same read-only exporter supports `--diagnose <scope-id>` inside the deployed Transcriber container. Use `--position-ms` for a specific book-relative playback position, or omit it for a bounded theta/pi search (12 windows, 12 anchors per window). For a live scope the exact duration is recovered from matching relevance observations if unique; otherwise supply `--duration-ms` from the actual audiobook, not the last retained window. Prepared duration is taken from the retained parent. The diagnostic hashes installed recognition source files against the last-known-good Git blobs at 34e8952. Identical sources support deterministic same-input equivalence, not an independent historical execution or proof that last night's inputs were identical. It runs the current canonical recognizer, validates the exact current local cache binding, payload checksum, source spans and PNG metadata/bytes using the existing validators; no cache touch or write. For Large-v3 it also verifies matching staged candidate and retained full transcript, reporting likely staged precedence. The result distinguishes recognized spans, edge withholding, missing/invalid cache, and missing annotations in validated assets. It does not send HTTP requests or claim bike presentation success. Database snapshots are separate and live state can change; repeat at the exact problematic position if necessary. Do not delete caches or roll back before collecting evidence. Output contains selected narration, keep local.

## S.2I.2: Shared engine synchronization and corpus comparison

The pinned Transcriber revision is now `2d99e6486852ed81b5fd2e3618cc21d1dfe5577e` (merged PR #80, including the S.2I.1 recognition changes in PR #79). Current recognition policy: explicit-notation-v10 / explicit-ast-latex-v8 / explicit-narration-v11. The [canonical roadmap](https://github.com/markrai/fitbaus-transcriber/blob/main/docs/ROADMAP.md) governs the bounded STEM milestone and subsequent repository consolidation. No independent production grammar is maintained here.

On the existing Heavy workstation, pull the merged change and run core CI (`ci.bat` on Windows) to prepare the exact upstream checkout and renderer dependencies. Then run:

```powershell
py -3.12 -m stem.notation_compare --save-current
```

The default baseline ID is the original Measurement candidate, `637e8907feabd0eb1d509d692821a18b7492f90e06416f39ca07faf0397f4a17`, previously reported as 678 annotations and 411 unique PNGs. Override with `--baseline-id` only for a deliberately different retained candidate, or use `--work-dir` for the existing nondefault checkpoint store. The command reads the content-addressed baseline, verifies retained transcript identity, window digests and baseline span text/timing, checks the renderer identity before regeneration, and builds a new candidate from the same complete checkpoint stream. The current identity, window digests and renderer must match before comparison. No ASR, GPU, server connection, Audiobookshelf credentials or publication is needed. With no save flag it writes no candidate; the explicit save flag uses the existing bounded local store for private review. It never replaces the baseline or publishes anything.

The JSON report distinguishes exact annotation parity from changes requiring review, listing added/removed/changed annotation positions and span digests, unchanged count, old/new policy and artifact identities, and old/new counts including withheld results. Changed source spans count as removed plus added; same spans with different LaTeX, rule or PNG hash count as changed. A change is not a correctness label. Semantic accuracy, population precision/recall and playback are not qualified by this comparison. Inspect changed expressions privately using the retained candidates in work/notation; do not publish their narration or image payloads. A renderer identity mismatch blocks comparison rather than conflating rendering changes with recognition. A missing baseline/checkpoint also blocks it. Do not retranscribe to manufacture comparable input.

If the strict comparison reports a renderer lock mismatch, use `py -3.12 -m stem.notation_compare --recognition-only`. This explicit read-only mode shares the exact pre-render recognition pass with candidate generation, checks complete retained identity and span timing, and requires a baseline with zero withheld annotations. It compares LaTeX, rule and exact source provenance, not PNG bytes. It does not invoke the renderer or save a candidate, and cannot be combined with --save-current. The strict rendered comparison still rejects any renderer identity mismatch. Renderer reproducibility remains a separate qualification task; do not modify hashes or weaken staged delivery validation.

## S.2I.3: Scientific notation compatibility

The shared engine pin is the merged canonical Transcriber revision `cdb346c6d1729093f338e22fefd9b0e57be2b461` (PR #81, CI #658 passed). The policy tuple is explicit-notation-v11 / explicit-ast-latex-v9 / explicit-narration-v12. Heavy maintains no independent production grammar. See the [canonical roadmap](https://github.com/markrai/fitbaus-transcriber/blob/main/docs/ROADMAP.md).

After core CI provisions the new pin, run `py -3.12 -m stem.notation_compare --recognition-only` on Titan using the same retained Measurement baseline. The preceding S.2I.2 run had 678/678 unchanged expressions across 7,000 cues and 112 windows, so the original complete candidate remains a comparable recognition baseline. Review every addition, removal and changed expression privately before advancing. Zero changes establishes parity for this book, not increased coverage or semantic accuracy. Renderer lock mismatch remains separately deferred; the command does not render, save, publish, retranscribe or access the server.

## S.2I.4B.1: Indefinite integral compatibility and review

Heavy now pins merged canonical Transcriber PR #82 at `ad18c4a576c8ca9d9fec5932f8ea8c0d5c6e172e` (CI #669 passed after retrying an Ubuntu package-download failure). The current policy tuple is explicit-notation-v12 / explicit-ast-latex-v10 / explicit-narration-v13. S.2I.3 preserved 678/678 expressions on Measurement. S.2I.4A identified explicit indefinite integral operands as the next target. The canonical roadmap retains the aggregate evidence and revised scope.

Run core CI, then `py -3.12 -m stem.notation_compare --recognition-only --review-name measurement-s2i4b1` against the original complete baseline. The normal stdout remains redacted. The optional private report at `work/stem-qualification/measurement-s2i4b1.json` contains only added, removed and changed annotations (LaTeX, rule and exact source spans, with no PNGs or unrelated narration) bound to the same comparison hashes. It is local, size-bounded, exclusive-create, never uploaded, and does not stage or render a candidate. Inspect changes before proceeding; use a new name for repeated runs. A gain in count is not proof of semantic accuracy. Treat changed spans as removal/addition pairs. No physical playback or rendered equivalence is claimed.

## S.2I.4B.1a: Cue-boundary correction

Pin canonical Transcriber PR #83 at `3d74ac0828ac7e31e1b816718f18f937bbd4e462` (CI #673 passed). Current policy is explicit-notation-v12 / explicit-ast-latex-v10 / explicit-narration-v14; only narration policy changed. The prior Measurement development run yielded 691 recognized annotations: 675 unchanged, 16 additions, three removals, no same-span changes. Source review classified the additions as faithful, two removals as unintended equation losses and the third as an incomplete differential product. The shared correction narrows split integral marker joining and guards signed fragments; no Heavy production grammar changes.

Run core CI to provision the exact pin, then `py -3.12 -m stem.notation_compare --recognition-only --review-name measurement-s2i4b1a`. Preserve the original report for comparison. Target 693 recognized annotations: 677 unchanged, the exact same 16 additions, only the previously identified incomplete fragment removed, zero changed. Validate the exact delta hashes, not merely the counts. A local report with a fresh name is required for private review; no renderer, staging or deployment. Correction qualification is pending.

## S.2I.4B.2: Bounded logarithm compatibility

Pin canonical Transcriber PR #84 at `62e9056fe4421abbb71e285ab21fe6deb75f2491` (CI #677 passed). The exact policy tuple is explicit-notation-v13 / explicit-ast-latex-v11 / explicit-narration-v15. Heavy imports the canonical implementation, adds compatibility coverage for explicit integer bases, numeric fractional arguments, compact products, nested log/ln/exp calls, cue provenance and abstention, and retains all integral regression fixtures.

The S.2I.4B.1a development corpus comparison passed: 693 recognized expressions (677 unchanged, 16 reviewed integral additions, one intentional removal, zero same-span changes). Recognition evidence SHA-256 `a72091950bca33a82fd48af5edec369c8b2820b53e9bde67fdb4749ee66cb173`; retained transcript SHA-256 `80e0f655ea578d2c274da0d5d2ac30e92e90e7fd0dab78506373cd7c6c18bdeb`. Run core CI after pulling the merged Heavy change, verify the .upstream commit and imported policy, then run `py -3.12 -m stem.notation_compare --recognition-only --review-name measurement-s2i4b2`. Compare the original 678-candidate delta with the prior corrected 693-expression private review (including exact spans, rules and LaTeX for the 16 integral additions); review any replacements or newly removed annotations. The saved original baseline remains immutable. No arbitrary target count, no renderer execution, no candidate publication, no independent accuracy or playback qualification. Use a fresh report name if repeating the comparison. Heavy CI and retained comparison pending.

## S.2I.4B.3: Bounded differential compatibility

Pin merged canonical Transcriber PR #85 at `be752ca9a85d1c5b662ea10021f69f80350d9377` (CI #683 passed). Policy tuple: explicit-notation-v14 / explicit-ast-latex-v11 / explicit-narration-v16. Heavy imports the shared implementation; compatibility tests cover explicit differential ratios/products, equality-gated compact differential equations, exact source spans, cue joins and conservative abstention. Preserve integral and logarithm fixtures. No duplicate production grammar or renderer change.

S.2I.4B.2 Measurement development delta review passed at 692 expressions: five new logarithmic annotations including four upgrades, two justified incomplete-fragment removals, all 16 reviewed integral additions preserved. Recognition evidence SHA-256 `51eb095737030f7eb456a51e9771f1b5035d2b6b2bfb1fa2df36ca332e114a34`. Retained transcript SHA-256 `80e0f655ea578d2c274da0d5d2ac30e92e90e7fd0dab78506373cd7c6c18bdeb`. The narrator defines exp as the inverse of the chosen log, including base 10. Compound arguments and trailing equality remain deferred. After merging and running core CI, verify the pinned upstream commit and run `py -3.12 -m stem.notation_compare --recognition-only --review-name measurement-s2i4b3`. Review against the original immutable 678-expression baseline and previous private review of the corrected 692-expression result, comparing exact source spans, rules and LaTeX, not counts alone. Use a fresh review name for repeats. Heavy CI and retained comparison pending; no independent semantic, renderer, or playback qualification.

## S.2I.4B.4: Bounded compound function compatibility

Pin merged canonical Transcriber PR #86 at `2b04ee477a9d9d2e1167515482af6dda1bb61337` (CI #687 passed). Policy tuple: explicit-notation-v15 / explicit-ast-latex-v12 / explicit-narration-v17. Compatibility fixtures cover repeated named-function identities, bounded compound log/exp relations, explicit inverse-relation continuation, exact source spans, LaTeX admission, cue joins and ambiguity rejection. Previous differential, logarithm and integral fixtures remain. No duplicate grammar or renderer changes.

S.2I.4B.3 Measurement development review passed at 695 expressions: three new differential annotations, all 21 earlier additions preserved at identical source spans, rules and LaTeX, no new removals or modifications. Heavy #96 CI #212 passed; local CI confirmation separate. Recognition evidence SHA-256 `0a316d3fc82bff5a09f8a30413c9bf3c0e9bf84fa2c657709522ed610a9c52e4`. Retained transcript SHA-256 `80e0f655ea578d2c274da0d5d2ac30e92e90e7fd0dab78506373cd7c6c18bdeb`. After merging and core CI, verify the pinned commit and run `py -3.12 -m stem.notation_compare --recognition-only --review-name measurement-s2i4b4`. Compare the immutable 678-expression baseline delta against the reviewed 695-expression private report, including the exact spans, LaTeX and rules of all 24 previously added annotations. Review replacements and losses individually, including expanded inverse relation chains; do not use a target count as acceptance. Use a fresh review name for repeats. Heavy CI and retained corpus comparison pending. No independent semantic, renderer or playback qualification.

## S.2I.5: Conservative orthographic alias compatibility

Pin merged canonical Transcriber PR #87 at `651cd6ae1939d4f7258952c9fbd2ef6a45b94c37` (CI #693 passed). Policy tuple: explicit-notation-v16 / explicit-ast-latex-v12 / explicit-narration-v18. Compatibility fixtures cover exact lexical and hyphenated logarithm aliases, structural equivalence, source spans, cue joins and ordinary-prose abstention. No duplicate grammar, renderer change, speculative homophones or transcript edits. Synthetic aliases are not evidence of observed ASR errors.

S.2I.4B.4 Measurement development review passed at 699 expressions: six faithful new compound-function spans, two justified replacements (incomplete named-function fragment and extended inverse equality), 23 earlier additions unchanged. Relative to immutable baseline: 670 unchanged, 29 additions, eight removals, zero same-span changes. Heavy #97 CI #214 passed. Recognition evidence SHA-256 `e4dbd873d63f1ca3f8d63730a6f1daa0c65f90d588bc0478bc571b12d015ce21`. Retained transcript SHA-256 `80e0f655ea578d2c274da0d5d2ac30e92e90e7fd0dab78506373cd7c6c18bdeb`. After merging and running core CI, verify the pinned upstream commit and run `py -3.12 -m stem.notation_compare --recognition-only --review-name measurement-s2i5`. Compare against the original immutable baseline and the reviewed 699-expression private report, including all 29 previously added annotation spans, rules and LaTeX and eight baseline removals. Exact parity is acceptable; review any new or replaced spans individually. Use a fresh review name for repeats. Heavy CI, local confirmation and retained review pending; independent semantic, renderer and playback qualification remain separate.

### S.2I.5 development delta-review pass

Canonical #87 CI #693 and Heavy #98 CI #216 passed; Heavy #99 CI #218 passed. Operator-reported local CI pass. Measurement v16/v12/v18: 703 recognized expressions, up four from 699; original immutable 678-expression baseline comparison 670 unchanged, 33 additions, eight removals, zero same-span modifications. All 29 earlier addition span hashes preserved and no new baseline removals; four new exact spans reviewed as faithful (two distinct variable-logarithm occurrences, one numeric logarithm, one signed numeric logarithm). The same-cue occurrences have non-overlapping offsets. Recognition SHA-256 `7e4ebcb59d9cab7ad13790cd741caf22939d566a1881e5695867cb2e669818a0`; transcript SHA-256 `80e0f655ea578d2c274da0d5d2ac30e92e90e7fd0dab78506373cd7c6c18bdeb`. 7,000 cues, 112 windows. Freeze this development reference without rewriting the original candidate or publishing. Earlier additions have matching span hashes; complete fresh semantic equivalence of their rendered output is not independently verified by the abbreviated delta review. No independent precision/recall, renderer or playback qualification. S.2I.6 measurement tooling merged in Heavy #99; see [independent review instructions](INDEPENDENT-REVIEW.md). No further construct expansion planned before consolidation.
