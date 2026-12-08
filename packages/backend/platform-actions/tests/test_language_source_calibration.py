"""Labelled short-source corpus for the shared A04/A06 language decision.

The two sets are independent: calibration examples establish the confidence
policy; the holdout checks generalization to different short natural prose.
An abstention is safe, but a wrong positive vote or a fallback is not.
"""

import pytest
from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError

CALIBRATION = {
    "en": (
        "I need a website.",
        "I am a freelancer.",
        "I build websites.",
        "Please build a website.",
        "Please request the deposit.",
        "I use browser devtools.",
        "Request deposit.",
        "Need deposit",
        "I am a designer.",
        "Write a borscht recipe.",
        "I need a translator.",
        "Design a simple logo.",
        "Please send the invoice.",
        "Payment before the project starts.",
        "I translate technical documents.",
        "I can edit videos.",
    ),
    "ru": (
        "Предоплата за презентацию, клиент Елена.",
        "Предоплата за презентацию.",
        "Предоплата за дизайн сайта.",
        "Мне нужен сайт.",
        "Я дизайнер.",
        "Напиши рецепт борща.",
        "Я работаю дизайнером.",
        "Нужно разработать логотип.",
        "Пожалуйста, пришлите счёт.",
        "Я пишу техническую документацию.",
        "Нужен аванс перед началом.",
        "Создайте страницу для кафе.",
        "Оплата до начала работ.",
        "Я занимаюсь монтажом видео.",
        "Мне нужна новая презентация.",
        "Помогите оформить заказ.",
    ),
    "es": (
        "Necesito un sitio web.",
        "Soy diseñador.",
        "Escribe una receta de sopa.",
        "Trabajo como diseñador.",
        "Necesito un anticipo.",
        "Quiero empezar.",
        "Por favor, envía la factura.",
        "Pago antes de comenzar.",
        "Diseña un logotipo sencillo.",
        "Traduzco documentos técnicos.",
        "Puedo editar un vídeo.",
        "Necesito una presentación nueva.",
        "Busco ayuda con mi web.",
        "Quiero confirmar el precio.",
        "Me dedico al diseño.",
        "Solicita el pago inicial.",
    ),
    "de": (
        "Ich brauche eine Website.",
        "Ich bin Grafikdesigner.",
        "Bitte sende die Rechnung.",
        "Zahlung vor dem Projektbeginn.",
    ),
    "fr": (
        "Je suis graphiste.",
        "Créez une nouvelle page.",
        "Envoyez la facture demain.",
        "Acompte avant le démarrage.",
    ),
    "it": (
        "Mi serve un sito.",
        "Sono un grafico freelance.",
        "Invia la fattura domani.",
        "Pagamento prima del progetto.",
    ),
    "pt": (
        "Preciso de um site.",
        "Trabalho como designer.",
        "Envie a fatura amanhã.",
        "Pagamento antes do projeto.",
    ),
    "nl": (
        "Ik ontwerp nieuwe websites.",
        "Stuur de factuur morgen.",
        "Ik heb een website nodig.",
        "Betaling voor het project.",
    ),
    "pl": (
        "Potrzebuję nowej strony internetowej.",
        "Jestem początkującym projektantem.",
        "Proszę wysłać fakturę.",
        "Wpłata przed rozpoczęciem projektu.",
    ),
    "uk": (
        "Мені потрібен сайт.",
        "Я працюю дизайнером.",
        "Надішліть рахунок завтра.",
        "Передоплата до початку роботи.",
    ),
}

HOLDOUT = {
    "en": (
        "I create simple websites.",
        "I enjoy creating websites.",
        "Can you design flyers?",
        "I write sales copy.",
        "Need a mobile application.",
        "Please pay the advance.",
        "I work with WordPress.",
        "Build an online store.",
        "I work from home.",
        "Could you update this?",
        "Send me the final invoice.",
        "I make short animations.",
        "We need a new brochure.",
        "This is my first project.",
        "Please confirm the payment.",
        "I offer translation services.",
    ),
    "ru": (
        "Мне нужен новый логотип.",
        "Я создаю простые сайты.",
        "Отправьте счёт до пятницы.",
        "Оплатите первый этап.",
        "Нужна помощь с текстом.",
        "Я работаю из дома.",
        "Сделайте интернет-магазин.",
        "Я начинающий специалист.",
        "Проверьте макет страницы.",
        "Требуется перевод документов.",
        "Подтвердите сумму предоплаты.",
        "Разработайте форму заявки.",
        "Я рисую иллюстрации.",
        "Нужно обновить приложение.",
        "Согласуйте сроки оплаты.",
        "Ищу специалиста по рекламе.",
    ),
    "es": (
        "Diseño páginas web sencillas.",
        "Busco un nuevo logotipo.",
        "Envía la factura hoy.",
        "Paga la primera fase.",
        "Necesito ayuda con textos.",
        "Trabajo desde casa.",
        "Crea una tienda online.",
        "Soy un ilustrador principiante.",
        "Revisa el diseño adjunto.",
        "Traduzco textos para empresas.",
        "Confirma el importe acordado.",
        "Actualiza nuestra aplicación.",
        "Hago animaciones cortas.",
        "Quiero contratar un traductor.",
        "Confirma la fecha de pago.",
        "Requiero ayuda con publicidad.",
    ),
    "de": (
        "Ich gestalte einfache Webseiten.",
        "Bitte bestätige die Zahlung.",
        "Erstelle einen neuen Entwurf.",
        "Ich arbeite von zuhause.",
    ),
    "fr": (
        "Je rédige des articles.",
        "Merci de confirmer le paiement.",
        "Créez une boutique en ligne.",
        "Je travaille à domicile.",
    ),
    "it": (
        "Scrivo testi per aziende.",
        "Conferma la somma concordata.",
        "Crea un nuovo logo.",
        "Lavoro da casa.",
    ),
    "pt": (
        "Faço pequenas animações.",
        "Confirme o valor combinado.",
        "Crie uma loja virtual.",
        "Trabalho a partir de casa.",
    ),
    "nl": (
        "Ik schrijf technische teksten.",
        "Bevestig het afgesproken bedrag.",
        "Maak een nieuw ontwerp.",
        "Ik werk vanuit huis.",
    ),
    "pl": (
        "Piszę teksty dla firm.",
        "Potwierdź kwotę zaliczki.",
        "Zaprojektuj nowy sklep.",
        "Pracuję w domu.",
    ),
    "uk": (
        "Я створюю прості сайти.",
        "Підтвердіть суму передоплати.",
        "Зробіть новий логотип.",
        "Я працюю вдома.",
    ),
    "zh": ("请确认付款币种。", "我需要一个网站。"),
    "ja": (
        "プロジェクト開始前に支払い通貨と金額を確認してください。",
        "新しいウェブサイトを作ってください。",
    ),
    "th": ("กรุณายืนยันสกุลเงินและจำนวนเงินก่อนเริ่มโครงการ", "ฉันออกแบบเว็บไซต์"),
}

# Additional challenge corpus of routine terse product inputs, with many
# two-word requests and closely related Cyrillic/Romance-language forms.
CHALLENGE = {
    "en": (
        "Need a website.", "Build me a website.", "Make a website for us.",
        "Write a short article.", "Can you write this?", "I am an artist.",
        "I am a developer.", "I design websites.", "I am new here.",
        "Looking for a writer.", "Please invoice me.", "Can we start tomorrow?",
        "Please pay before delivery.", "Need upfront payment.", "Pay the first half.",
        "Need a new logo.", "I know Python.", "I work in design.", "I make videos.",
        "Need technical help.", "Let's agree on pricing.", "I have no experience.",
        "I'm a student.", "We need this soon.", "Need help with translation.",
        "Create an email template.", "Write a product description.",
        "Please send your portfolio.", "I work in marketing.", "I'll update the design.",
    ),
    "ru": (
        "Нужен сайт.", "Нужна визитка.", "Сделайте сайт для кафе.",
        "Напишите короткую статью.", "Можете написать текст?", "Я художник.",
        "Я разработчик.", "Я делаю сайты.", "Я здесь впервые.", "Ищу копирайтера.",
        "Выставьте мне счёт.", "Можем начать завтра?", "Оплата перед доставкой.",
        "Нужна предоплата.", "Оплатите первую половину.", "Нужен новый логотип.",
        "Я знаю Python.", "Работаю в дизайне.", "Я делаю видео.",
        "Нужна техническая помощь.", "Давайте согласуем стоимость.",
        "У меня нет опыта.", "Я студент.", "Это нужно срочно.",
        "Нужна помощь с переводом.", "Создайте шаблон письма.",
        "Напишите описание товара.", "Пришлите ваше портфолио.", "Работаю в маркетинге.",
    ),
    "es": (
        "Necesito una web.", "Quiero una página web.", "Crea una web para nosotros.",
        "Escribe un artículo corto.", "¿Puedes escribir esto?", "Soy artista.",
        "Soy desarrollador.", "Diseño sitios web.", "Soy nuevo aquí.", "Busco un redactor.",
        "Envíame la factura.", "¿Podemos empezar mañana?", "Pago antes de la entrega.",
        "Necesito un adelanto.", "Paga la primera mitad.", "Necesito un logo.",
        "Sé programar en Python.", "Trabajo en diseño.", "Hago vídeos.",
        "Necesito ayuda técnica.", "Acordemos el precio.", "No tengo experiencia.",
        "Soy estudiante.", "Lo necesitamos pronto.", "Necesito ayuda para traducir.",
        "Crea una plantilla de correo.", "Escribe una descripción del producto.",
        "Envía tu portafolio.", "Trabajo en marketing.", "Actualizaré el diseño.",
    ),
}


def _identified(text: str) -> str | None:
    try:
        language = source_language(text, field="sample")
    except StructuredOutputValidationError as exc:
        assert "language_source_unresolved:sample" in exc.reason
        return None
    # Authored text must not turn into a metadata-only fallback.
    assert language is not None
    return language


@pytest.mark.parametrize(
    ("expected", "text"),
    [(language, text) for corpus in (CALIBRATION, HOLDOUT, CHALLENGE)
     for language, samples in corpus.items() for text in samples],
)
def test_short_source_never_positively_selects_wrong_language(expected, text):
    assert _identified(text) in (expected, None)


@pytest.mark.parametrize(
    ("corpus", "minimum_identified"),
    [(CALIBRATION, 47), (HOLDOUT, 66), (CHALLENGE, 52)],
    ids=["calibration", "holdout", "challenge"],
)
def test_calibrated_coverage_does_not_regress(corpus, minimum_identified):
    # Keep the measured improvement, not just precision through abstention.
    identified = sum(
        _identified(text) == expected
        for expected, samples in corpus.items()
        for text in samples
    )
    assert identified >= minimum_identified


@pytest.mark.parametrize(("expected", "text"), [
    ("en", "I need a website."),
    ("en", "I am a freelancer."),
    ("en", "I build websites."),
    ("en", "Please request the deposit."),
    ("en", "I create simple websites."),
    ("ru", "Я работаю дизайнером."),
    ("es", "Trabajo como diseñador."),
])
def test_ordinary_short_sources_are_identifiable(expected, text):
    assert _identified(text) == expected


@pytest.mark.parametrize("text", ["website", "freelancer", "design", "marketing", "Client: Elena."])
def test_ambiguous_source_is_not_a_locale_fallback(text):
    assert _identified(text) is None
