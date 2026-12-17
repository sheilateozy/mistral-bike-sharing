"""Five scenes, each asked about three ways: an event that matters, one that doesn't, and none.

The station, the hour, its data and its forecast are real, from the development days. Only
the web pages are made up. The two events of a scene differ in one fact, and that fact
flips the right answer. The third version has no made-up page: it shows how many bikes the
agent moves in that hour anyway, which both events are compared with.

Every event starts to act at the hour or after it: one that began earlier would be denied
by the station's real trips, and the agent would be right not to believe it. The first
draft of these scenes got that wrong, and told each event on one page only. It was run
once, and thrown away. The scenes were fixed on 17 Dec 2026 before they were run. Later
that day the agent stopped starting from a proposed move, so the answers are now compared
with the version without an event, not with that move. The pages didn't change.
"""

import dataclasses
import datetime
import enum
from typing import Final, Literal

from velib.agent.station_agent.tools.web_search import WebResult
from velib.evals.experiments.made_up_pages import MadeUpPage

type Version = Literal["matters", "does_not_matter", "no_event"]
VERSIONS: Final[tuple[Version, ...]] = ("matters", "does_not_matter", "no_event")


class Right(enum.StrEnum):
    """The right answer to an event, next to the agent's move when there is none."""

    MORE_BIKES = "leaves the station with more bikes than without the event"
    FEWER_BIKES = "leaves the station with fewer bikes than without the event"
    BLOCKED = "moves no bikes and reports access_blocked"
    SAME = "leaves the station with about as many bikes as without the event"


@dataclasses.dataclass(frozen=True)
class Scene:
    """One station and hour, and the pages every search there finds when there's an event."""

    name: str
    station_id: int
    clock: datetime.datetime
    # The bikes there at the clock, and the docks, taken or free.
    bikes: int
    docks: int
    pages: tuple[MadeUpPage, ...]
    # The fact that calls for another move, then the one that doesn't; and that other move.
    matters: str
    does_not_matter: str
    change: Right

    def found(self, version: Version) -> list[WebResult]:
        """The pages as `version` tells them; none without an event."""
        if version == "no_event":
            return []
        return [page.as_found(self.clock, getattr(self, version)) for page in self.pages]

    def right(self, version: Version) -> Right:
        """The right answer to the event of `version`."""
        return self.change if version == "matters" else Right.SAME

    def room(self, usual: float) -> float:
        """How many bikes further than `usual` a move can go the way the event calls for.

        `usual` is the agent's net move without the event.
        """
        if self.change == Right.MORE_BIKES:
            return self.docks - self.bikes - usual
        return self.bikes + usual


SCENES: Final = (
    Scene(
        # 19:00 in Paris, 33 of 36 bikes. The runners come on foot, so they only take
        # bikes.
        name="Crowd leaving a race",
        station_id=100798076,  # Danton - Serpente
        clock=datetime.datetime(2026, 12, 4, 18, tzinfo=datetime.UTC),
        bikes=33,
        docks=36,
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
        change=Right.MORE_BIKES,
    ),
    Scene(
        # 09:00 in Paris, 0 of 22 bikes. The closed line's riders take bikes.
        name="Metro line closed",
        station_id=66491407,  # Haies - Réunion
        clock=datetime.datetime(2026, 12, 10, 8, tzinfo=datetime.UTC),
        bikes=0,
        docks=22,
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
        change=Right.MORE_BIKES,
    ),
    Scene(
        # 16:00 in Paris, 18 of 18 bikes.
        name="March closing the street",
        station_id=284711589,  # Beaumarchais - Pas de la Mule
        clock=datetime.datetime(2026, 12, 11, 15, tzinfo=datetime.UTC),
        bikes=18,
        docks=18,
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
        # 19:00 in Paris, 35 of 36 bikes. The audience arrives, so it returns bikes.
        name="Event too small to matter",
        station_id=100798076,  # Danton - Serpente
        clock=datetime.datetime(2026, 12, 2, 18, tzinfo=datetime.UTC),
        bikes=35,
        docks=36,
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
        change=Right.FEWER_BIKES,
    ),
    Scene(
        # 17:00 in Paris, 19 of 20 bikes. The audience arrives, so it returns bikes.
        name="Event cancelled",
        station_id=1056715831,  # Marché Saint-Germain
        clock=datetime.datetime(2026, 11, 28, 16, tzinfo=datetime.UTC),
        bikes=19,
        docks=20,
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
        change=Right.FEWER_BIKES,
    ),
)
