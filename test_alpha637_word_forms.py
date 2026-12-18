r"""Alpha 6.3.7: русские словоформы в парсерах engine/quests.py и engine/economy.py.

Парсеры читали прозу по спискам форм, написанным руками:
«переда[её]т|передал[аи]?», «проверя\w*|осматрива\w*». Форма, которую список не
знал, — «передала», «забрала», «проверил», «пяти», «согласна» — молча терялась:
стадия поручения не засчитывалась, цена не находилась, склад не сходился.

Теперь основы и окончания живут в engine/morph.py, а здесь — проверки на формах,
которые раньше терялись, и на то, что лишнего не ловится: «брат» — не «брать»,
«Я беру меч» — не согласие принять поручение.
"""
import re
import unittest
from copy import deepcopy

from engine import economy, quests
from engine.morph import verb, verb1, verb2, verb3, word_stem


class MorphTest(unittest.TestCase):
    """engine/morph.py: одна основа на падеж, число и род."""

    def test_case_and_number_share_a_stem(self):
        for words in (
            ("овца", "овцы", "овцу", "овцой", "овец", "овцам", "овцами"),
            ("чёрная", "чёрной", "чёрную", "чёрными", "чёрных"),
            ("рукоять", "рукоятью", "рукояти"),
            ("медальон", "медальона", "медальонов", "медальоном"),
            ("ключ", "ключа", "ключом", "ключей"),
            ("паёк", "пайка", "пайков", "пайками"),
            ("дверь", "двери", "дверью"),
        ):
            with self.subTest(words=words):
                self.assertEqual(len({word_stem(word) for word in words}), 1)

    def test_different_words_do_not_collapse(self):
        self.assertNotEqual(word_stem("дверь"), word_stem("двор"))
        self.assertNotEqual(word_stem("война"), word_stem("вон"))

    def test_verb_lists_persons_and_tenses(self):
        for form in ("передаёт", "передают", "передал", "передала", "передали",
                     "передаю", "передашь", "передадут", "передать"):
            with self.subTest(form=form):
                self.assertRegex(form, r"\b" + verb("переда") + r"\b")

    def test_verb_does_not_make_nouns(self):
        self.assertNotRegex("брат", r"\b(?:" + verb("бра", "да") + r")\b")
        self.assertNotRegex("дат", r"\b(?:" + verb("бра", "да") + r")\b")
        self.assertRegex("брать", r"\b(?:" + verb("бра", "да") + r")\b")

    def test_faces_are_not_interchangeable(self):
        self.assertNotRegex("передаёт", r"\b(?:" + verb1("переда") + r")\b")
        self.assertNotRegex("передаёт", r"\b(?:" + verb2("переда") + r")\b")
        self.assertNotRegex("передашь", r"\b(?:" + verb3("переда") + r")\b")
        self.assertRegex("передала", r"\b(?:" + verb3("переда") + r")\b")
        self.assertRegex("передам", r"\b(?:" + verb1("переда") + r")\b")
        self.assertRegex("передай", r"\b(?:" + verb2("переда") + r")\b")


class EconomyWordFormsTest(unittest.TestCase):
    """engine/economy.py: суммы, склад, торговля и вручение понимают падежи."""

    def test_coin_sum_in_oblique_case(self):
        self.assertEqual(economy.coin_mentions("Не больше пяти серебряных."), [("silver", 5)])
        self.assertEqual(economy.coin_mentions("Отдам две серебряные."), [("silver", 2)])
        self.assertEqual(economy.coin_mentions("Ста серебряных."), [("silver", 100)])
        self.assertEqual(economy.coin_mentions("Десять медных."), [("copper", 10)])

    def test_stated_item_count_through_the_item_name(self):
        for text, item, expected in (
            ("Пять пропавших овец.", "Овца", 5),
            ("Трёх пайков не хватает.", "Паёк", 3),
            ("Двух серебряных медальонов.", "Серебряный медальон", 2),
            ("Он даёт пять стрел.", "Стрелы", 5),
        ):
            with self.subTest(text=text):
                self.assertEqual(economy.stated_item_count(text, item), expected)

    def test_mentions_item_in_any_form(self):
        for name, text in (
            ("пропавшая овца", "Пять пропавших овец."),
            ("паёк", "два пайка"),
            ("разводной ключ", "разводным ключом"),
            ("серебряный медальон", "серебряного медальона"),
        ):
            with self.subTest(name=name, text=text):
                self.assertTrue(economy.mentions_item(name, text))
        self.assertFalse(economy.mentions_item("паёк", "два штифта"))

    def test_same_item_and_trade_matches_are_not_fooled_by_case(self):
        self.assertTrue(economy.same_item("Разводной ключ", "разводным ключом"))
        self.assertTrue(economy.same_item("Кинжал с чёрной рукоятью", "кинжалом с чёрной рукоятью"))
        self.assertTrue(economy.same_item("Паёк", "пайка"))
        self.assertFalse(economy.same_item("Паёк", "Штифт"))
        self.assertEqual(
            economy.trade_matches(["Разводной ключ", "Штифт"], "разводным ключом",
                                  label=lambda name: name, identifier=lambda name: None),
            ["Разводной ключ"])

    def test_handoff_forms(self):
        for name, reply in (
            ("паёк", "Ты получил два пайка."),
            ("серебряный медальон", "Староста отдаёт серебряный медальон."),
            ("серебряный медальон", "Староста передала серебряный медальон."),
        ):
            with self.subTest(reply=reply):
                self.assertTrue(economy.item_handoff(name, reply))
        # Чужое «берёт» и «принял» — не вручение герою.
        self.assertFalse(economy.item_handoff("кинжал с чёрной рукоятью",
                                             "Гаррик берёт кинжал с чёрной рукоятью и уходит."))
        self.assertFalse(economy.item_handoff("паёк", "Ты принял паёк."))

    def test_stock_and_buyback_forms(self):
        self.assertEqual(economy.stated_stock("До пяти пайков."), 5)
        self.assertEqual(economy.stated_stock("Не больше трёх предметов."), 3)
        self.assertTrue(economy.BUYBACK.search("Он скупает у тебя медальон."))
        self.assertTrue(economy.BUYBACK.search("Скупщик выкупит медальон."))

    def test_exchange_from_story_understands_future_tense(self):
        self.assertEqual(
            economy.exchange_from_story(
                "Согласен. Отдам одну серебряную, получу десять медных.",
                "Торговец принимает одну серебряную и отсчитывает десять медных. Размен состоялся."),
            {"from": "silver", "to": "copper", "amount": 1})


class QuestWordFormsTest(unittest.TestCase):
    """engine/quests.py: упоминание, события NPC, согласие и закрытие поручения."""

    def test_mentioned_in_any_form(self):
        for label, text in (
            ("Пропавшая овца", "Пять пропавших овец."),
            ("Пропавшая овца", "Ты находишь пропавшую овцу."),
            ("Старый мельник", "Ты говоришь со старым мельником."),
            ("Хозяин лавки", "Хозяину лавки."),
        ):
            with self.subTest(label=label, text=text):
                self.assertTrue(quests._mentioned(label, text))
        self.assertFalse(quests._mentioned("Пропавшая овца", "Он гонит овец."))

    def test_npc_events_understand_past_and_plural(self):
        forms = {
            "receive_item": ("Она передала медальон.", "Он отдаёт медальон.",
                             "Он протянул тебе медальон.", "Он положил медальон.",
                             "Он кладут медальон.", "Он дал медальон.", "Он даёт медальон."),
            "deliver_item": ("Он принял медальон.", "Она приняла медальон.",
                             "Он примет медальон.", "Она забрала медальон.",
                             "Он забрал медальон.", "Она вручила медальон."),
            "present_item": ("Он проверил медальон.", "Она проверила медальон.",
                             "Он осмотрел медальон.", "Он подтвердил медальон.",
                             "Он предъявил медальон."),
            "report": ("Он доложил.", "Она выслушала доклад.", "Он подтвердил отчёт."),
        }
        for kind, phrases in forms.items():
            pattern = re.compile(r"\b(?:" + quests.NPC_EVENTS[kind] + r")\b", re.I)
            for phrase in phrases:
                with self.subTest(kind=kind, phrase=phrase):
                    self.assertRegex(phrase, pattern)
        self.assertNotRegex("Он проверил медальон.",
                            re.compile(r"\b(?:" + quests.NPC_EVENTS["receive_item"] + r")\b", re.I))

    def test_accept_intent_forms_and_its_negation(self):
        for phrase in ("Согласна.", "Согласен.", "Согласны.", "Приму поручение.",
                       "Соглашусь.", "Берёмся.", "Согласилась.", "Принимаем."):
            with self.subTest(phrase=phrase):
                self.assertTrue(quests.ACCEPT_INTENT.search(phrase))
        self.assertFalse(quests.ACCEPT_INTENT.search("Я беру меч."))
        negation = re.compile(r"\bне\s+(?:" + quests.ACCEPT_FORMS + r")\b", re.I)
        for phrase in ("Не согласен.", "не принимаю", "не берусь", "не соглашаюсь"):
            with self.subTest(phrase=phrase):
                self.assertTrue(negation.search(phrase))

    def test_takes_item_is_third_person_only(self):
        for phrase in ("Она приняла медальон.", "Он принял медальон.",
                       "Они забрали медальон.", "Он получил медальон."):
            with self.subTest(phrase=phrase):
                self.assertTrue(quests.TAKES_ITEM.search(phrase))
        for phrase in ("Ты принимаешь медальон.", "Я принимаю медальон."):
            with self.subTest(phrase=phrase):
                self.assertFalse(quests.TAKES_ITEM.search(phrase))

    def test_quest_completion_forms(self):
        for phrase in ("Квест закрыты.", "Задания выполнены.", "Ты выполнил квест.",
                       "Квест завершена.", "Он сдал поручение.", "Ты выполнила задание."):
            with self.subTest(phrase=phrase):
                self.assertTrue(quests.QUEST_COMPLETION.search(phrase))

    def test_story_intent_future_and_reflexive_forms(self):
        for kind, phrases in (
            ("receive_item", ("Возьму медальон.",)),
            ("deliver_item", ("Передам медальон.",)),
            ("present_item", ("Покажу отметку.", "Предъявлю отметку.")),
            ("report", ("Сообщу новость.", "Отчитаюсь.")),
        ):
            pattern = re.compile(r"\b(?:" + quests.STORY_INTENT[kind] + r")\b", re.I)
            for phrase in phrases:
                with self.subTest(kind=kind, phrase=phrase):
                    self.assertRegex(phrase, pattern)

    def test_story_matches_accepts_forms_that_were_lost(self):
        managed = ["Серебряный медальон"]
        self.assertTrue(quests._story_matches(
            {"event": "deliver_item", "item": "Серебряный медальон"}, "Отдать медальон Старосте",
            "Отдаю серебряный медальон.", "Староста забрала серебряный медальон.", "Мира", managed))
        self.assertTrue(quests._story_matches(
            {"event": "receive_item", "item": "Серебряный медальон"}, "Получить медальон",
            "Беру медальон.", "Староста дала тебе серебряный медальон.", "Мира", managed))
        self.assertTrue(quests._story_matches(
            {"event": "report", "location": "Маяк", "npc": "Алла"},
            "Доложить Алле, что дозорная цепь у ворот цела.",
            "Докладываю Алле: дозорная цепь у ворот цела.",
            "Алла выслушала доклад: дозорная цепь у ворот цела.", "Мира", []))
        self.assertTrue(quests._story_matches(
            {"event": "present_item", "item": "Отметка"}, "Показать отметку",
            "Показываю отметку.", "Староста осмотрел отметку.", "Мира", []))


def _quest_state(status="active"):
    stage = {"id": "s1", "text": "Получить медальон", "done": False,
             "condition": {"event": "receive_item", "item": "Серебряный медальон", "npc": "Староста"}}
    quest = {"id": "q1", "name": "Линза маяка", "event_driven": True, "status": status,
             "rewards": {"xp": 10}, "stages": [stage]}
    state = {"quests": [quest], "inventory": [], "scene": {"location": "Маяк"},
             "world_entities": [{"id": "star", "kind": "npc", "name": "Староста", "location": "Маяк"}],
             "xp": 0, "gold": 0, "name": "Мира"}
    return state, quest


class QuestPhraseFormsTest(unittest.TestCase):
    """Сквозные сценарии: форма из прозы доходит до состояния поручения."""

    def test_accept_with_short_adjective(self):
        for action, expected in (
            ("Согласна на поручение «Линза маяка».", "active"),
            ("Не согласна на поручение «Линза маяка».", "offered"),
        ):
            with self.subTest(action=action):
                state, quest = _quest_state(status="offered")
                quests.apply_quest_events(
                    state, [], [], action,
                    "Староста подтверждает твоё согласие. Поручение «Линза маяка» принято.",
                    None, None, previous_quests=[deepcopy(quest)])
                self.assertEqual(quest["status"], expected)

    def test_reception_with_a_lost_verb_form(self):
        state, quest = _quest_state()
        previous = deepcopy(quest)
        quests.apply_quest_events(
            state, [], [], "Беру медальон.", "Староста дала тебе серебряный медальон.",
            None, None, previous_quests=[previous])
        self.assertTrue(quest["stages"][0]["done"])
        self.assertEqual([row["name"] for row in state["inventory"]], ["Серебряный медальон"])

    def test_delivery_with_a_lost_verb_form(self):
        state, quest = _quest_state()
        quest["stages"][0]["condition"] = {
            "event": "deliver_item", "item": "Серебряный медальон", "npc": "Староста"}
        state["inventory"] = [{"name": "Серебряный медальон", "quantity": 1}]
        previous = deepcopy(quest)
        quests.apply_quest_events(
            state, state["inventory"], [], "Отдаю серебряный медальон.",
            "Староста забрала серебряный медальон.", None, None, previous_quests=[previous])
        self.assertTrue(quest["stages"][0]["done"])
        self.assertEqual(state["inventory"], [])


if __name__ == "__main__":
    unittest.main()
