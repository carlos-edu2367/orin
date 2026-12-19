from __future__ import annotations

import logging
import re
import time

import pytest

from agentos.agentic.speak_stream import (
    LIBRA_TAG_BY_VOCAL_MARKER,
    PTBRProsodicChunker,
    PTBRTextNormalizer,
    SpeakStreamParser,
)
from agentos.live_voice.text_normalizer import (
    LIBRA_INLINE_TAGS,
    map_vocal_markers_to_inline_tags,
    normalize_for_tts,
    number_to_words_en,
    number_to_words_es,
    number_to_words_pt,
    ordinal_to_words_pt,
    outside_tags,
    resolve_normalization_profile,
)


class TestProfileResolutionAndTags:
    @pytest.mark.parametrize(
        ("provider", "expected"),
        [
            ("libra_local", "strict_spoken"),
            ("libra", "strict_spoken"),
            ("kokoro", "strict_spoken"),
            ("chatterbox", "strict_spoken"),
            ("local_sidecar", "strict_spoken"),
            ("LIBRA_LOCAL", "strict_spoken"),
            ("openai", "light"),
            ("elevenlabs", "light"),
            ("cartesia", "light"),
            ("openrouter", "light"),
            ("system", "light"),
            ("browser", "light"),
            ("", "light"),
        ],
    )
    def test_resolve_normalization_profile(self, provider: str, expected: str) -> None:
        assert resolve_normalization_profile(provider) == expected

    @pytest.mark.parametrize(
        ("marker", "expected_tag"),
        [
            ("[riso]", "<laugh>"),
            ("[risos]", "<laugh>"),
            ("[laugh]", "<laugh>"),
            ("[riso leve]", "<chuckle>"),
            ("[chuckle]", "<chuckle>"),
            ("[suspiro]", "<sigh>"),
            ("[sigh]", "<sigh>"),
            ("[pausa]", "<short pause>"),
            ("[pausa curta]", "<short pause>"),
            ("[pause]", "<short pause>"),
            ("[pausa longa]", "<long pause>"),
            ("[gasp]", "<gasp>"),
            ("[breath]", "<breath>"),
            ("[inspira]", "<breath>"),
            ("[expira]", "<exhales>"),
            ("[tosse]", "<cough>"),
            ("[clear_throat]", "<throat-clearing>"),
            ("[pigam]", "<throat-clearing>"),
        ],
    )
    def test_map_vocal_markers_when_supported(self, marker: str, expected_tag: str) -> None:
        out = map_vocal_markers_to_inline_tags(
            f"Oi {marker} tudo bem",
            supports_inline_tags=True,
        )
        assert expected_tag in out
        assert marker not in out

    def test_map_vocal_markers_strips_when_unsupported(self) -> None:
        raw = "[riso] Olá <sigh> [pausa longa] mundo <short pause>!"
        out = normalize_for_tts(raw, lang="pt", profile="strict_spoken", supports_inline_tags=False)
        assert "<" not in out
        assert ">" not in out
        assert "[" not in out
        assert "]" not in out
        assert out == "Olá mundo!"

    def test_native_libra_tags_preserved_untouched(self) -> None:
        raw = "Olá <laugh> temos R$ 1.250,50 <short pause> até 16/12/2026 <sigh>!"
        out = normalize_for_tts(raw, lang="pt", profile="strict_spoken", supports_inline_tags=True)
        assert "<laugh>" in out
        assert "<short pause>" in out
        assert "<sigh>" in out
        assert "mil duzentos e cinquenta reais e cinquenta centavos" in out
        assert "dezesseis de dezembro de dois mil e vinte e seis" in out
        assert not re.search(r"\d", out)

    def test_outside_tags_never_modifies_libra_tags(self) -> None:
        text = "abc <laugh> def <short pause> ghi"
        out = outside_tags(text, lambda s: s.upper())
        assert out == "ABC <laugh> DEF <short pause> GHI"
        assert "<laugh>" in LIBRA_INLINE_TAGS
        assert "<throat-clearing>" in LIBRA_INLINE_TAGS


class TestNumberConverters:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (0, "zero"),
            (1, "um"),
            (14, "catorze"),
            (42, "quarenta e dois"),
            (100, "cem"),
            (101, "cento e um"),
            (1000, "mil"),
            (1200, "mil e duzentos"),
            (1250, "mil duzentos e cinquenta"),
            (1501, "mil quinhentos e um"),
            (2026, "dois mil e vinte e seis"),
            (40974, "quarenta mil novecentos e setenta e quatro"),
            (1_000_000, "um milhão"),
            (2_000_000, "dois milhões"),
            (1_000_000_000, "um bilhão"),
            (2_000_000_000_000, "dois trilhões"),
            (-30, "menos trinta"),
        ],
    )
    def test_pt_cardinals(self, value: int, expected: str) -> None:
        assert number_to_words_pt(value) == expected

    def test_pt_feminine_agreement(self) -> None:
        assert number_to_words_pt(1, feminine=True) == "uma"
        assert number_to_words_pt(2, feminine=True) == "duas"
        assert number_to_words_pt(200, feminine=True) == "duzentas"
        assert number_to_words_pt(202, feminine=True) == "duzentas e duas"

    @pytest.mark.parametrize(
        ("value", "fem", "expected"),
        [
            (1, False, "primeiro"),
            (1, True, "primeira"),
            (2, True, "segunda"),
            (21, False, "vigésimo primeiro"),
            (100, False, "centésimo"),
            (101, True, "centésima primeira"),
        ],
    )
    def test_pt_ordinals(self, value: int, fem: bool, expected: str) -> None:
        assert ordinal_to_words_pt(value, feminine=fem) == expected

    def test_en_and_es_cardinals(self) -> None:
        assert number_to_words_en(0) == "zero"
        assert number_to_words_en(2026) == "two thousand twenty-six"
        assert number_to_words_en(1_500_000) == "one million five hundred thousand"
        assert number_to_words_es(0) == "cero"
        assert number_to_words_es(21) == "veintiuno"
        assert number_to_words_es(2026) == "dos mil veintiséis"
        assert number_to_words_es(2_000_000) == "dos millones"


class TestPTBRStrictSpokenRules:
    def test_currencies(self) -> None:
        assert normalize_for_tts("R$ 1.250,50") == (
            "mil duzentos e cinquenta reais e cinquenta centavos"
        )
        assert normalize_for_tts("R$ 1,00") == "um real"
        assert normalize_for_tts("R$ 0,50") == "cinquenta centavos"
        assert normalize_for_tts("R$ 1.000.000,00") == "um milhão de reais"
        assert normalize_for_tts("R$ 2,5 milhões") == "dois vírgula cinco milhões de reais"
        assert normalize_for_tts("US$ 49,90") == "quarenta e nove dólares e noventa centavos"
        assert normalize_for_tts("$49.90") == "quarenta e nove dólares e noventa centavos"
        assert normalize_for_tts("€ 100") == "cem euros"
        assert normalize_for_tts("£ 50") == "cinquenta libras"
        assert normalize_for_tts("£ 2") == "duas libras"

    def test_dates_quarters_and_ranges(self) -> None:
        assert normalize_for_tts("Q4/2026") == "quarto trimestre de dois mil e vinte e seis"
        assert normalize_for_tts("Q1/2026") == "primeiro trimestre de dois mil e vinte e seis"
        assert normalize_for_tts("01 a 15/10") == "primeiro a quinze de outubro"
        assert normalize_for_tts("16/12/2026") == "dezesseis de dezembro de dois mil e vinte e seis"
        assert normalize_for_tts("2026-12-16") == "dezesseis de dezembro de dois mil e vinte e seis"
        assert normalize_for_tts("01/05") == "primeiro de maio"

    def test_times_and_durations(self) -> None:
        assert normalize_for_tts("15h30") == "quinze horas e trinta minutos"
        assert normalize_for_tts("15:30") == "quinze horas e trinta minutos"
        assert normalize_for_tts("1h") == "uma hora"
        assert normalize_for_tts("2h") == "duas horas"
        assert normalize_for_tts("14:00") == "catorze horas"
        assert normalize_for_tts("250ms") == "duzentos e cinquenta milissegundos"
        assert normalize_for_tts("2.4s") == "dois vírgula quatro segundos"
        assert normalize_for_tts("15min") == "quinze minutos"

    def test_percentages_with_signs(self) -> None:
        assert normalize_for_tts("-30%") == "menos trinta por cento"
        assert normalize_for_tts("−30%") == "menos trinta por cento"
        assert normalize_for_tts("+12,5%") == "mais doze vírgula cinco por cento"
        assert normalize_for_tts("3,66%") == "três vírgula sessenta e seis por cento"

    def test_versions_ports_and_technical_units(self) -> None:
        assert normalize_for_tts("v1.2.3") == "versão um ponto dois ponto três"
        assert normalize_for_tts("localhost:8000") == "localhost porta oito mil"
        assert normalize_for_tts("16 kHz") == "dezesseis quilohertz"
        assert normalize_for_tts("24 kHz") == "vinte e quatro quilohertz"
        assert normalize_for_tts("2.4 GB") == "dois vírgula quatro gigabytes"
        assert normalize_for_tts("500 MB") == "quinhentos megabytes"
        assert normalize_for_tts("128 KB") == "cento e vinte e oito quilobytes"
        assert normalize_for_tts("2 TB") == "dois terabytes"
        assert normalize_for_tts("30°C") == "trinta graus Celsius"
        assert normalize_for_tts("450M") == "quatrocentos e cinquenta milhões"
        assert normalize_for_tts("0.3B") == "zero vírgula três bilhões"

    def test_ordinals_fractions_multipliers_and_romans(self) -> None:
        assert normalize_for_tts("1º lugar e 2ª etapa e 3° teste") == (
            "primeiro lugar e segunda etapa e terceiro teste"
        )
        assert normalize_for_tts("1/2 xícara, 1/3 da meta e 3/4 do total") == (
            "meio xícara, um terço da meta e três quartos do total"
        )
        assert normalize_for_tts("8.7x mais rápido e 2x menor") == (
            "oito vírgula sete vezes mais rápido e duas vezes menor"
        )
        assert normalize_for_tts("No século XXI, capítulo IV, fase II.") == (
            "No século vinte e um, capítulo quatro, fase dois."
        )

    def test_cpf_cnpj_and_phone_never_read_as_billions(self) -> None:
        cpf_out = normalize_for_tts("CPF 123.456.789-01")
        assert "bilh" not in cpf_out
        assert "milh" not in cpf_out
        assert "cê pê éfe" in cpf_out
        assert "um dois três, quatro cinco seis, sete oito nove, zero um" in cpf_out

        phone_out = normalize_for_tts("Ligue para (11) 98765-4321")
        assert "mil" not in phone_out
        assert "um um, nove oito sete seis cinco, quatro três dois um" in phone_out

        cnpj_out = normalize_for_tts("CNPJ 12.345.678/0001-90")
        assert "cê êne pê jota" in cnpj_out
        assert "milh" not in cnpj_out
        assert not re.search(r"\d", cnpj_out)

    def test_numbers_decimals_and_negatives(self) -> None:
        assert normalize_for_tts("1.501 clientes") == "mil quinhentos e um clientes"
        assert normalize_for_tts("3,14") == "três vírgula catorze"
        assert normalize_for_tts("3.14") == "três vírgula catorze"
        assert normalize_for_tts("3,05") == "três vírgula zero cinco"
        assert normalize_for_tts("-42 e −7") == "menos quarenta e dois e menos sete"
        assert normalize_for_tts("Resposta 42 em 2026") == (
            "Resposta quarenta e dois em dois mil e vinte e seis"
        )

    def test_abbreviations_symbols_and_acronyms(self) -> None:
        out = normalize_for_tts(
            "Sr. Silva, Sra. Ana, Dr. João, Dra. Maria na Av. Paulista, etc., "
            "p.ex. item nº 5, aprox. máx. 10 & mín. 2, obs. A vs. B."
        )
        for expected in (
            "senhor",
            "senhora",
            "doutor",
            "doutora",
            "avenida",
            "etcétera",
            "por exemplo",
            "número cinco",
            "aproximadamente",
            "máximo dez e mínimo dois",
            "observação",
            "versus",
        ):
            assert expected in out

        sym_out = normalize_for_tts("x >= 5, y <= 10, z ≈ 20, A → B, 2 + 2 = 4")
        assert "maior ou igual a cinco" in sym_out
        assert "menor ou igual a dez" in sym_out
        assert "aproximadamente vinte" in sym_out
        assert "A para B" in sym_out
        assert "dois mais dois igual a quatro" in sym_out

        acronyms_in = (
            "API SQL CPF CNPJ URL HTTP HTTPS STT TTS VAD GPU CPU LLM VRAM PDF MCP JSON ONNX CUDA"
        )
        acronyms_out = normalize_for_tts(acronyms_in)
        for token in (
            "á pê i",
            "ésse quê éle",
            "cê pê éfe",
            "cê êne pê jota",
            "u érre éle",
            "agá tê tê pê",
            "agá tê tê pê ésse",
            "ésse tê tê",
            "tê tê ésse",
            "vê á dê",
            "gê pê u",
            "cê pê u",
            "éle éle ême",
            "vê rã",
            "pê dê éfe",
            "ême cê pê",
            "jeison",
            "ônix",
            "cuda",
        ):
            assert token in acronyms_out

    def test_markdown_code_urls_paths_and_custom_pronunciations(self) -> None:
        raw = (
            "## Resumo\n"
            "Veja **detalhes** em [documentação](https://example.com/docs) "
            "ou https://orin.local/api/v1.\n"
            "![img](https://example.com/a.png)\n"
            "Arquivo: `src/agentos/live_voice/session.py`.\n"
            "```python\nprint(123)\n```"
        )
        out = normalize_for_tts(
            raw,
            lang="pt",
            profile="strict_spoken",
            custom_pronunciations={"Orin": "Órin"},
        )
        assert "```" not in out
        assert "print" not in out
        assert "https" not in out
        assert "documentação" in out
        assert "session ponto py" in out
        assert "/" not in out
        assert "##" not in out
        assert "**" not in out

        custom_out = normalize_for_tts(
            "O Orin monitora o CPA na Educly.",
            custom_pronunciations={"Orin": "Órin", "CPA": "cê pê á", "Educly": "Edúcli"},
        )
        assert custom_out == "O Órin monitora o cê pê á na Edúcli."


class TestLightProfileAndOtherLanguages:
    def test_light_profile_keeps_numbers_and_strips_markdown(self) -> None:
        raw = "[riso] **Total:** R$ 1.250,50 em [site](https://example.com) às 15h30."
        out_no_tags = normalize_for_tts(
            raw,
            lang="pt",
            profile="light",
            supports_inline_tags=False,
        )
        assert out_no_tags == "Total: R$ 1.250,50 em site às 15h30."

        out_with_tags = normalize_for_tts(
            raw,
            lang="pt",
            profile="light",
            supports_inline_tags=True,
        )
        assert out_with_tags == "<laugh> Total: R$ 1.250,50 em site às 15h30."

    def test_english_normalization(self) -> None:
        raw = "On 2026-12-16 at 15:30, Dr. Smith paid $49.90 (-30%) for 2.4 GB on localhost:8000."
        out = normalize_for_tts(raw, lang="en", profile="strict_spoken")
        assert "December sixteenth, two thousand twenty-six" in out
        assert "fifteen hours and thirty minutes" in out
        assert "doctor Smith" in out
        assert "forty-nine dollars and ninety cents" in out
        assert "minus thirty percent" in out
        assert "two point four gigabytes" in out
        assert "localhost port eight thousand" in out
        assert not re.search(r"\d", out)

    def test_spanish_normalization(self) -> None:
        raw = "El 16/12/2026 a las 15:30, Sr. López pagó € 100 (-30%) por 2,4 GB."
        out = normalize_for_tts(raw, lang="es", profile="strict_spoken")
        assert "dieciséis de diciembre de dos mil veintiséis" in out
        assert "quince horas y treinta minutos" in out
        assert "señor López" in out
        assert "cien euros" in out
        assert "menos treinta por ciento" in out
        assert "dos coma cuatro gigabytes" in out
        assert not re.search(r"\d", out)


class TestIdempotencySpeakStreamAndPerformance:
    @pytest.mark.parametrize(
        "sample",
        [
            "O valor é R$ 1.250,50 até 16/12/2026 às 15h30 com desconto de -30%.",
            "[riso] A API usa 2.4 GB de VRAM em 24 kHz rodando a 8.7x!",
            "De 01 a 15/10 tivemos 1.501 chamados (3,66%) para 40.974 vendas no Q4/2026.",
            "CPF 123.456.789-01, telefone (11) 98765-4321, versão v1.2.3 em localhost:8000.",
        ],
    )
    def test_idempotency_double_pass_and_zero_digits(self, sample: str) -> None:
        once = normalize_for_tts(sample, lang="pt", profile="strict_spoken", supports_inline_tags=True)
        twice = normalize_for_tts(once, lang="pt", profile="strict_spoken", supports_inline_tags=True)
        assert once == twice
        assert not re.search(r"\d", once)

    def test_idempotency_after_legacy_ptbr_text_normalizer(self) -> None:
        legacy = PTBRTextNormalizer()
        raw = "A API custa R$ 1.250,50 às 14h30 com 3,5% de taxa e 2h de suporte."
        legacy_out = legacy.normalize(raw)
        final_out = normalize_for_tts(legacy_out, lang="pt", profile="strict_spoken")
        assert "mil duzentos e cinquenta reais e cinquenta centavos" in final_out
        assert "catorze horas e trinta minutos" in final_out
        assert "três vírgula cinco por cento" in final_out
        assert "duas horas" in final_out
        assert "á pê i" in final_out
        assert "reais reais" not in final_out
        assert "horas horas" not in final_out
        assert not re.search(r"\d", final_out)
        assert normalize_for_tts(final_out, lang="pt", profile="strict_spoken") == final_out

    def test_speak_stream_parser_optional_preserve_libra_tags(self) -> None:
        assert LIBRA_TAG_BY_VOCAL_MARKER["riso"] == "<laugh>"
        assert LIBRA_TAG_BY_VOCAL_MARKER["suspiro"] == "<sigh>"
        assert LIBRA_TAG_BY_VOCAL_MARKER["pausa"] == "<short pause>"

        parser = SpeakStreamParser(preserve_libra_tags=True)
        res = parser.feed("<speak>[riso] Olá pessoal, [pausa] tudo certo por aí?</speak>")
        fin = parser.finish()
        chunks = res.chunks + fin.chunks
        visual = res.visual_delta + fin.visual_delta

        assert "[" not in visual
        assert "<laugh>" not in visual
        assert "<short pause>" not in visual
        combined_tts = " ".join(c.tts_text for c in chunks)
        assert "<laugh>" in combined_tts
        assert "<short pause>" in combined_tts

    def test_latency_benchmark_under_ci_budget_per_sentence(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        sentences = [
            "[riso] O faturamento do Q4/2026 foi R$ 1.250,50 com crescimento de +12,5%!",
            "De 01 a 15/10 foram 1.501 clientes (3,66%) para 40.974 vendas totais.",
            "O modelo Libra-TTS tem 450M parâmetros, usa 2.4 GB de VRAM e roda a 8.7x em 24 kHz.",
            "Acesse src/agentos/live_voice/session.py na v1.2.3 rodando em localhost:8000.",
            "Reunião com Dr. Silva às 15h30 sobre a API, SQL, STT, TTS e latência de 250ms.",
        ]
        # Warm-up
        for s in sentences:
            normalize_for_tts(s, lang="pt", profile="strict_spoken", supports_inline_tags=True)

        iterations = 40
        t0 = time.perf_counter()
        for _ in range(iterations):
            for s in sentences:
                normalize_for_tts(
                    s,
                    lang="pt",
                    profile="strict_spoken",
                    supports_inline_tags=True,
                )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        avg_ms = elapsed_ms / (iterations * len(sentences))
        logger = logging.getLogger(__name__)
        with caplog.at_level(logging.INFO):
            logger.info("normalize_for_tts latency avg=%.3f ms/sentence", avg_ms)
        # L10: CI-safe margin (< 10 ms/sentence) while logging actual observed latency.
        assert avg_ms < 10.0, f"Expected < 10.0 ms/sentence, got {avg_ms:.3f} ms"


class TestRedTeamPhase1Regressions:
    def test_c1_currency_mid_sentence_preserves_preceding_space(self) -> None:
        assert normalize_for_tts("A API custa R$ 1.250,50 às 14h", lang="pt") == (
            "A á pê i custa mil duzentos e cinquenta reais e cinquenta centavos às catorze horas"
        )
        assert normalize_for_tts("paid $49.90", lang="en") == (
            "paid forty-nine dollars and ninety cents"
        )
        assert normalize_for_tts("pagó € 100 ayer", lang="es") == "pagó cien euros ayer"
        assert normalize_for_tts("Faturamos R$ 2,5 milhões este ano", lang="pt") == (
            "Faturamos dois vírgula cinco milhões de reais este ano"
        )
        assert normalize_for_tts("Desconto de -R$ 50,00 hoje", lang="pt") == (
            "Desconto de menos cinquenta reais hoje"
        )

    def test_h1_year_and_numeric_ranges_not_read_as_phones(self) -> None:
        assert normalize_for_tts("2026-2027", lang="pt") == (
            "dois mil e vinte e seis a dois mil e vinte e sete"
        )
        assert normalize_for_tts("Período 1939-1945", lang="pt") == (
            "Período mil novecentos e trinta e nove a mil novecentos e quarenta e cinco"
        )
        assert normalize_for_tts("Leva 15-20 minutos", lang="pt") == "Leva quinze a vinte minutos"
        assert normalize_for_tts("De 1000-2000 reais", lang="pt") == "De mil a dois mil reais"
        assert normalize_for_tts("2026-2027", lang="en") == (
            "two thousand twenty-six to two thousand twenty-seven"
        )
        # Phones with DDD and 5+4 mobile phones stay phones
        assert normalize_for_tts("Ligue para (11) 98765-4321", lang="pt") == (
            "Ligue para um um, nove oito sete seis cinco, quatro três dois um"
        )
        assert normalize_for_tts("Meu número é 98765-4321", lang="pt") == (
            "Meu número é nove oito sete seis cinco, quatro três dois um"
        )
        assert normalize_for_tts("Telefone 3456-7890", lang="pt") == (
            "Telefone três quatro cinco seis, sete oito nove zero"
        )

    def test_h2_slash_enumerations_preserved_and_real_paths_formatted(self) -> None:
        assert normalize_for_tts("CI/CD/DevOps", lang="pt") == "CI CD DevOps"
        assert normalize_for_tts("Sim/Não/Talvez", lang="pt") == "Sim Não Talvez"
        assert normalize_for_tts("TCP/IP/UDP", lang="pt") == "TCP IP UDP"
        assert normalize_for_tts("Read/Write/Execute", lang="en") == "Read Write Execute"
        # Strong path signals still format leaf cleanly
        assert normalize_for_tts("Abra src/agentos/live_voice/session.py", lang="pt") == (
            "Abra session ponto py"
        )
        assert normalize_for_tts("Veja /etc/nginx/nginx.conf", lang="pt") == (
            "Veja nginx ponto conf"
        )
        assert normalize_for_tts("Rode ./scripts/run.sh", lang="pt") == "Rode run ponto sh"
        assert normalize_for_tts("Leia ~/docs/readme.md", lang="pt") == "Leia readme ponto md"
        assert normalize_for_tts(r"Em C:\Users\User\notes.txt", lang="pt") == (
            "Em notes ponto txt"
        )
        assert normalize_for_tts("Pasta src/agentos/live_voice/session", lang="pt") == (
            "Pasta session"
        )

    def test_h3_currency_compact_scales(self) -> None:
        assert normalize_for_tts("R$ 10k", lang="pt") == "dez mil reais"
        assert normalize_for_tts("R$ 1.5M", lang="pt") == "um vírgula cinco milhões de reais"
        assert normalize_for_tts("$10K", lang="en") == "ten thousand dollars"
        assert normalize_for_tts("R$ 2B", lang="pt") == "dois bilhões de reais"
        assert normalize_for_tts("R$ 1M", lang="pt") == "um milhão de reais"
        assert normalize_for_tts("Custa R$ 10k no plano anual", lang="pt") == (
            "Custa dez mil reais no plano anual"
        )

    def test_m1_three_decimal_places_zero_int_vs_pt_thousands_units(self) -> None:
        assert normalize_for_tts("0.500", lang="pt") == "zero vírgula quinhentos"
        assert normalize_for_tts("0.001", lang="pt") == "zero vírgula zero zero um"
        assert normalize_for_tts("0.500%", lang="pt") == "zero vírgula quinhentos por cento"
        assert normalize_for_tts("0.500 ms", lang="pt") == "zero vírgula quinhentos milissegundos"
        assert normalize_for_tts("1.500 ms", lang="pt") == "mil e quinhentos milissegundos"
        assert normalize_for_tts("1.024 MB", lang="pt") == "mil e vinte e quatro megabytes"
        assert normalize_for_tts("2.4 GB", lang="pt") == "dois vírgula quatro gigabytes"

    def test_m2_feminine_agreement_thousands_and_domain_nouns(self) -> None:
        assert normalize_for_tts("1.502 vendas", lang="pt") == "mil quinhentas e duas vendas"
        assert normalize_for_tts("2.000 pessoas", lang="pt") == "duas mil pessoas"
        assert normalize_for_tts("2 mil pessoas", lang="pt") == "duas mil pessoas"
        assert normalize_for_tts("200 mil contas", lang="pt") == "duzentas mil contas"
        for noun in (
            "aulas",
            "contas",
            "mensagens",
            "compras",
            "demandas",
            "metas",
            "taxas",
            "chamadas",
            "perguntas",
            "respostas",
            "linhas",
            "frases",
            "palavras",
            "vozes",
            "fases",
            "etapas",
            "telas",
            "abas",
            "pastas",
            "rotas",
            "tabelas",
            "chaves",
            "regras",
            "opções",
            "sessões",
            "conversas",
            "conexões",
            "integrações",
            "parcelas",
            "faturas",
            "notas",
            "estrelas",
            "semanas",
            "décadas",
        ):
            assert normalize_for_tts(f"2 {noun}", lang="pt") == f"duas {noun}"

    def test_m3_abbreviations_no_false_positives_for_max_no_st(self) -> None:
        assert normalize_for_tts("Falei com o Max.", lang="pt") == "Falei com o Max."
        assert normalize_for_tts("Say hi to Max.", lang="en") == "Say hi to Max."
        assert normalize_for_tts("Max. 10", lang="pt") == "máximo dez"
        assert normalize_for_tts("Max. 10", lang="en") == "maximum ten"
        assert normalize_for_tts("valor max. permitido", lang="pt") == "valor máximo permitido"
        assert normalize_for_tts("I said no.", lang="en") == "I said no."
        assert normalize_for_tts("Item No. 5", lang="en") == "Item number five"
        assert normalize_for_tts("Main St.", lang="en") == "Main St."

    def test_m4_single_letter_romans_avoid_d_c_l_m(self) -> None:
        assert normalize_for_tts("parte D", lang="pt") == "parte D"
        assert normalize_for_tts("etapa C", lang="pt") == "etapa C"
        assert normalize_for_tts("fase M", lang="pt") == "fase M"
        assert normalize_for_tts("nível L", lang="pt") == "nível L"
        assert normalize_for_tts("fase I, capítulo V, século X", lang="pt") == (
            "fase um, capítulo cinco, século décimo"
        )
        assert normalize_for_tts("fase II, capítulo IV, século XII, século XXI", lang="pt") == (
            "fase dois, capítulo quatro, século doze, século vinte e um"
        )

    def test_m5_comparisons_generics_and_restricted_html_stripping(self) -> None:
        assert normalize_for_tts("a < b e c > d", lang="pt") == "a menor que b e c maior que d"
        assert normalize_for_tts("a < b and c > d", lang="en") == (
            "a less than b and c greater than d"
        )
        assert normalize_for_tts("a < b y c > d", lang="es") == "a menor que b y c mayor que d"
        assert normalize_for_tts("a<b e c>d", lang="pt") == "a menor que b e c maior que d"
        assert normalize_for_tts("Retorna List<String>", lang="pt") == "Retorna List String"
        assert normalize_for_tts("<div>Olá <b>mundo</b></div>", lang="pt") == "Olá mundo"
        assert normalize_for_tts(
            "Olá <laugh> a < b <short pause> c > d",
            lang="pt",
            supports_inline_tags=True,
        ) == "Olá <laugh> a menor que b <short pause> c maior que d"

    def test_m6_and_m8_degrees_vs_ordinals_and_ten_scale_ratings(self) -> None:
        assert normalize_for_tts("45° de inclinação", lang="pt") == (
            "quarenta e cinco graus de inclinação"
        )
        assert normalize_for_tts("-5°", lang="pt") == "menos cinco graus"
        assert normalize_for_tts("ângulo de 15°", lang="pt") == "ângulo de quinze graus"
        assert normalize_for_tts("3° teste", lang="pt") == "terceiro teste"

        assert normalize_for_tts("nota 7/10", lang="pt") == "nota sete de dez"
        assert normalize_for_tts("10/10", lang="pt") == "dez de dez"
        assert normalize_for_tts("dia 7/10", lang="pt") == "dia sete de outubro"
        assert normalize_for_tts("em 10/10", lang="pt") == "em dez de outubro"
        assert normalize_for_tts("07/10", lang="pt") == "sete de outubro"
        assert normalize_for_tts("01/05", lang="pt") == "primeiro de maio"
        assert normalize_for_tts("15/10/2026", lang="pt") == (
            "quinze de outubro de dois mil e vinte e seis"
        )

    def test_m9_m10_l8_huge_numbers_redos_100kb_and_double_space_libra_tags(self) -> None:
        # L8: double-spaced Libra tags normalized cleanly
        assert normalize_for_tts(
            "Oi <short  pause> tudo bem <long   pause>!",
            lang="pt",
            supports_inline_tags=True,
        ) == "Oi <short pause> tudo bem <long pause>!"
        assert outside_tags("abc <short  pause> def", str.upper) == "ABC <short pause> DEF"

        # M9: huge integer strings (> 4300 digits) never raise ValueError
        for huge in (
            "9" * 5000,
            "-" + "9" * 5000,
            "R$ " + "9" * 5000,
            "1." + "5" * 5000,
            "9" * 5000 + "ms",
        ):
            out = normalize_for_tts(huge, lang="pt")
            assert isinstance(out, str)
            assert not re.search(r"\d", out)

        # M10: adversarial ReDoS / 100KB payloads finish quickly without hanging
        payloads = [
            "[" * 50_000 + "](https://example.com)",
            "a." * 25_000 + ":80",
            "a/" * 25_000 + "b",
            "1." + "000." * 10_000,
            "palavra " * 13_000,  # > 100KB
        ]
        for payload in payloads:
            t0 = time.perf_counter()
            out = normalize_for_tts(payload, lang="pt")
            elapsed = time.perf_counter() - t0
            assert isinstance(out, str)
            assert elapsed < 1.5, f"Adversarial payload took too long: {elapsed:.3f}s"

    def test_speak_stream_parser_char_by_char_hides_libra_tags_from_visual(self) -> None:
        parser = SpeakStreamParser(preserve_libra_tags=True)
        raw = "<speak>Oi <laugh> tudo bem? <short pause> Vamos lá!</speak>"
        visual_parts: list[str] = []
        chunks = []
        for ch in raw:
            res = parser.feed(ch)
            visual_parts.append(res.visual_delta)
            chunks.extend(res.chunks)
        fin = parser.finish()
        visual_parts.append(fin.visual_delta)
        chunks.extend(fin.chunks)

        visual = "".join(visual_parts)
        assert visual == "Oi tudo bem? Vamos lá!"
        assert "<laugh>" not in visual
        assert "<short pause>" not in visual

        combined_tts = " ".join(c.tts_text for c in chunks)
        assert "<laugh>" in combined_tts
        assert "<short pause>" in combined_tts
        assert "Oi <laugh> tudo bem? <short pause> Vamos lá!" == combined_tts

    def test_ptbr_chunker_preserves_libra_tags_and_never_cuts_mid_sentence(self) -> None:
        chunker = PTBRProsodicChunker(preserve_libra_tags=True)
        # Even across 110+ chars with `<short pause>` and `<long pause>`, never splits mid-sentence
        prefix = "Hoje estamos testando cuidadosamente o fluxo completo de síntese de voz local sem nenhuma pontuação no trecho"
        assert 104 <= len(prefix) <= 112
        text = (
            f"{prefix} <short pause> continuando imediatamente com bastante texto adicional "
            "para verificar que nenhuma frase ou tag é quebrada ao meio <long pause> antes da pontuação final."
        )
        chunks = chunker.feed(text) + chunker.flush()
        assert len(chunks) == 1
        for chunk in chunks:
            assert chunk.tts_text.count("<") == chunk.tts_text.count(">")
            assert "<short" not in chunk.tts_text or "<short pause>" in chunk.tts_text
            assert "<long" not in chunk.tts_text or "<long pause>" in chunk.tts_text
        combined = " ".join(c.tts_text for c in chunks)
        assert "<short pause>" in combined
        assert "<long pause>" in combined
