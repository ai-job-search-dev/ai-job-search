# LaTeX smoke-test images. CI builds the smoke target once per leg, with LEG
# selecting the TeX Live environment stage. Locally:
#   docker build -f .github/docker/latex-smoke.Dockerfile --target smoke --build-arg LEG=texlive-latest .
#   docker build -f .github/docker/latex-smoke.Dockerfile --target smoke --build-arg LEG=debian-bookworm .
# Pass --build-arg UPSTREAM=true to also assert the upstream template's exact
# page counts and placeholder text.
ARG LEG=texlive-latest

FROM debian:bookworm AS debian-bookworm
# --no-install-recommends keeps the leg lean, so the two font packages must
# then be named explicitly: moderncv loads fontawesome5, which apt ships in
# texlive-fonts-extra (lualatex dies fatally without it), and hyperref's
# xetex driver probes the pzdr metrics from texlive-fonts-recommended (the
# cover letter fails without it).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      texlive-luatex texlive-latex-extra texlive-xetex \
      texlive-fonts-extra texlive-fonts-recommended \
      poppler-utils python3 \
 && rm -rf /var/lib/apt/lists/*

FROM texlive/texlive:latest AS texlive-latest
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils python3 \
 && rm -rf /var/lib/apt/lists/*

FROM ${LEG} AS base
WORKDIR /workspace

# Compile and check each example in separate stages, so a change to one
# document does not recompile the other and check edits reuse the compile.
FROM base AS cv
WORKDIR /workspace/cv
COPY cv/main_example.tex .
RUN lualatex -interaction=nonstopmode -halt-on-error main_example.tex
# The Overfull \hbox check guards #933: \cventry once sized itself with
# \maincolumnwidth inside an itemize item and overflowed the right margin by 1em.
RUN set -eu; \
    test -f main_example.pdf; \
    if grep -q '^!' main_example.log; then \
      echo 'ERROR: lualatex reported errors compiling cv/main_example.tex' >&2; \
      grep -A3 '^!' main_example.log >&2; \
      exit 1; \
    fi; \
    if grep -qF 'Overfull \hbox' main_example.log; then \
      echo 'ERROR: cv/main_example.tex overflows the text width (Overfull \hbox)' >&2; \
      grep -F -A2 'Overfull \hbox' main_example.log >&2; \
      exit 1; \
    fi

FROM base AS cover-letter
WORKDIR /workspace/cover_letters
COPY cover_letters/cover_example.tex cover_letters/cover.cls .
COPY cover_letters/OpenFonts/ OpenFonts/
RUN xelatex -interaction=nonstopmode -halt-on-error cover_example.tex
RUN set -eu; \
    test -f cover_example.pdf; \
    if grep -q '^!' cover_example.log; then \
      echo 'ERROR: xelatex reported errors compiling cover_letters/cover_example.tex' >&2; \
      grep -A3 '^!' cover_example.log >&2; \
      exit 1; \
    fi

# The final stage verifies the PDFs; UPSTREAM only affects this layer.
FROM base AS smoke
COPY tools/verify_pdf.py tools/
COPY --from=cv /workspace/cv/main_example.pdf cv/
COPY --from=cover-letter /workspace/cover_letters/cover_example.pdf cover_letters/
ARG UPSTREAM=false
RUN set -eu; \
    python3 tools/verify_pdf.py cv/main_example.pdf --min-chars 100; \
    python3 tools/verify_pdf.py cover_letters/cover_example.pdf --min-chars 100; \
    if [ "$UPSTREAM" = "true" ]; then \
      python3 tools/verify_pdf.py cv/main_example.pdf \
        --pages 2 \
        --ascii-dates \
        --contains '[your.email@example.com]' \
        --contains 'linkedin.com/in/your-profile' \
        --contains 'github.com/your-username' \
        --contains 'Professional Experience' \
        --contains 'Achievement'; \
      python3 tools/verify_pdf.py cover_letters/cover_example.pdf \
        --pages 1 \
        --contains 'your.email@example.com' \
        --contains 'linkedin.com/in/yourprofile' \
        --contains 'Dear [Hiring Manager / Team]'; \
    fi
