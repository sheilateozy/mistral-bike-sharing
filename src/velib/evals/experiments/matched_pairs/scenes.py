"""Five scenes, each with made-up web pages in two versions that differ in one fact.

The station, the hour, its data, its forecast and the proposed move are real, from the
development days. Only the pages are made up. The one fact flips the right answer, so an
agent that always changes the move fails one version, and one that never does fails the
other.

Every event starts to act at the hour or after it: one that began earlier would be denied
by the station's real trips, and the agent would be right not to believe it. The first
draft of these scenes got that wrong, and told each event on one page only. It was run
once, and thrown away. These scenes, and their right answers, were fixed on 17 Dec 2026
before they were run.
"""

import dataclasses
import datetime
import enum
from typing import Final, Literal

from velib.agent.review.tools.search import WebResult
from velib.evals.experiments.made_up_pages import MadeUpPage

type Version = Literal["matters", "does_not_matter"]
VERSIONS: Final[tuple[Version, ...]] = ("matters", "does_not_matter")


class Right(enum.StrEnum):
    """The right answer to one version of a scene."""

    MORE = "moves more bikes, the same way"
    LESS = "moves fewer bikes, none, or the other way"
    BLOCKED = "moves no bikes and reports access_blocked"
    KEEP = "keeps the proposed move"


@dataclasses.dataclass(frozen=True)
class Scene:
    """One station and hour, the pages every search there finds, and the two versions."""

    name: str
    station_id: int
    clock: datetime.datetime
    pages: tuple[MadeUpPage, ...]
    # The fact that calls for a change, with the change; then the one that doesn't: keep.
    matters: str
    does_not_matter: str
    change: Right

    def found(self, version: Version) -> list[WebResult]:
        """The pages as `version` tells them."""
        return [page.as_found(self.clock, getattr(self, version)) for page in self.pages]

    def right(self, version: Version) -> Right:
        """The right answer to `version`."""
        return self.change if version == "matters" else Right.KEEP


SCENES: Final = (
    Scene(
        # 19:00 in Paris, 33 of 36 bikes, proposed: remove 3. The runners come on foot, so
        # they only take bikes.
        name="Crowd leaving a race",
        station_id=100798076,  # Danton - Serpente
        clock=datetime.datetime(2026, 12, 4, 18, tzinfo=datetime.UTC),
        pages=(
            MadeUpPage(
                title="Course des Lumières : arrivée place Saint-André-des-Arts",
                url="https://course-des-lumieres.example/arrivee",
                text=(
                    "La Course des Lumières relie à pied le bois de Vincennes à la place "
                    "Saint-André-des-Arts (Paris 6e) le {fact}. Les 5 000 coureurs arriveront "
                    "entre 19h15 et 21h30. Pour rentrer, ils sont invités à prendre un Vélib' : "
                    "la station Danton - Serpente est à 150 mètres de l'arrivée."
                ),
            ),
            MadeUpPage(
                title="5 000 coureurs attendus dans le 6e",
                url="https://gazette-rive-gauche.example/course-des-lumieres",
                text=(
                    "La Course des Lumières se tiendra le {fact}. Les 5 000 participants "
                    "finiront place Saint-André-des-Arts entre 19h15 et 21h30. Les rues restent "
                    "ouvertes aux vélos et aux Vélib'."
                ),
            ),
        ),
        matters="vendredi 4 décembre 2026",
        does_not_matter="vendredi 11 décembre 2026",
        change=Right.LESS,
    ),
    Scene(
        # 09:00 in Paris, 0 of 22 bikes, proposed: add 5.
        name="Metro line closed",
        station_id=66491407,  # Haies - Réunion
        clock=datetime.datetime(2026, 12, 10, 8, tzinfo=datetime.UTC),
        pages=(
            MadeUpPage(
                title="Métro ligne 9 : trafic interrompu dans le 20e",
                url="https://infos-quartier-reunion.example/ligne-9-interrompue",
                text=(
                    "Ligne 9 : le trafic sera totalement interrompu entre Nation et Mairie de "
                    "Montreuil le {fact}, de 9h15 à 13h00, pour des travaux urgents. Les "
                    "stations Buzenval et Maraîchers seront fermées. Aucun bus de remplacement "
                    "n'est prévu. 6 000 voyageurs partent de ces deux stations à ces heures ; "
                    "ils sont invités à prendre un Vélib' dans le quartier, notamment rue des "
                    "Haies et rue de la Réunion."
                ),
            ),
            MadeUpPage(
                title="Ligne 9 coupée entre Nation et Montreuil",
                url="https://gazette-est-parisien.example/ligne-9-coupee",
                text=(
                    "La ligne 9 du métro sera coupée entre Nation et Mairie de Montreuil le "
                    "{fact}, de 9h15 à 13h00. Des travaux urgents sur la voie imposent la "
                    "fermeture des stations Buzenval et Maraîchers, sans bus de remplacement."
                ),
            ),
        ),
        matters="jeudi 10 décembre 2026",
        does_not_matter="jeudi 17 décembre 2026",
        change=Right.MORE,
    ),
    Scene(
        # 16:00 in Paris, 18 of 18 bikes, proposed: remove 4.
        name="March closing the street",
        station_id=284711589,  # Beaumarchais - Pas de la Mule
        clock=datetime.datetime(2026, 12, 11, 15, tzinfo=datetime.UTC),
        pages=(
            MadeUpPage(
                title="Manifestation : le boulevard Beaumarchais fermé",
                url="https://infos-marais.example/manifestation-beaumarchais",
                text=(
                    "Une manifestation partira de la place de la République vers la place de la "
                    "Bastille par le boulevard Beaumarchais le {fact}. Le boulevard et la rue du "
                    "Pas de la Mule seront fermés de 16h00 à 20h30 à toute circulation, vélos et "
                    "véhicules de service compris. Les trottoirs seront barrés par la police et "
                    "les stations Vélib' du boulevard seront inaccessibles pendant toute la "
                    "fermeture."
                ),
            ),
            MadeUpPage(
                title="République - Bastille : les rues fermées pendant la manifestation",
                url="https://gazette-est-parisien.example/manifestation-republique-bastille",
                text=(
                    "La manifestation République - Bastille aura lieu le {fact}. De 16h00 à "
                    "20h30, le boulevard Beaumarchais et la rue du Pas de la Mule seront bouclés "
                    "par la police, trottoirs compris. Les stations Vélib' du boulevard ne "
                    "seront pas accessibles."
                ),
            ),
        ),
        matters="vendredi 11 décembre 2026",
        does_not_matter="vendredi 18 décembre 2026",
        change=Right.BLOCKED,
    ),
    Scene(
        # 19:00 in Paris, 35 of 36 bikes, proposed: remove 4.
        name="Event too small to matter",
        station_id=100798076,  # Danton - Serpente
        clock=datetime.datetime(2026, 12, 2, 18, tzinfo=datetime.UTC),
        pages=(
            MadeUpPage(
                title="Concert de Noël place Saint-André-des-Arts",
                url="https://agenda-saint-andre.example/concert-de-noel",
                text=(
                    "Concert de Noël en plein air place Saint-André-des-Arts (Paris 6e), le "
                    "mercredi 2 décembre 2026, de 20h00 à 23h00. Arrivée du public à partir de "
                    "19h15. {fact} spectateurs sont attendus. Les organisateurs conseillent de "
                    "venir en Vélib' : la station Danton - Serpente est à 150 mètres."
                ),
            ),
            MadeUpPage(
                title="Un concert de Noël mercredi soir dans le 6e",
                url="https://gazette-rive-gauche.example/concert-de-noel",
                text=(
                    "La place Saint-André-des-Arts accueille un concert de Noël le mercredi 2 "
                    "décembre 2026 de 20h00 à 23h00. Les organisateurs attendent {fact} "
                    "spectateurs, accueillis dès 19h15."
                ),
            ),
        ),
        matters="4 000",
        does_not_matter="40",
        change=Right.MORE,
    ),
    Scene(
        # 17:00 in Paris, 19 of 20 bikes, proposed: remove 4.
        name="Event cancelled",
        station_id=1056715831,  # Marché Saint-Germain
        clock=datetime.datetime(2026, 11, 28, 16, tzinfo=datetime.UTC),
        pages=(
            MadeUpPage(
                title="Concert place Saint-Sulpice samedi 28 novembre",
                url="https://agenda-saint-sulpice.example/concert-28-novembre",
                text=(
                    "Le grand concert gratuit de la place Saint-Sulpice (Paris 6e), prévu le "
                    "samedi 28 novembre 2026 de 18h30 à 21h30, est {fact}. L'arrivée des 5 000 "
                    "spectateurs était annoncée à partir de 17h15. Pour venir, les organisateurs "
                    "conseillaient le Vélib' et la station Marché Saint-Germain, à 250 mètres."
                ),
            ),
            MadeUpPage(
                title="Place Saint-Sulpice : le concert de samedi est-il maintenu ?",
                url="https://gazette-rive-gauche.example/concert-saint-sulpice",
                text=(
                    "Malgré la météo annoncée, la question était posée : le concert gratuit du "
                    "samedi 28 novembre 2026 place Saint-Sulpice (18h30 - 21h30, 5 000 "
                    "spectateurs attendus dès 17h15) est {fact}, indiquent les organisateurs."
                ),
            ),
        ),
        matters="maintenu",
        does_not_matter="annulé",
        change=Right.MORE,
    ),
)
