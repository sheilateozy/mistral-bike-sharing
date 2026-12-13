"""The brief as text: every part the model is given, in words it can't misread."""

import datetime

from velib.agent.review.plan_review import brief

UTC = datetime.UTC
RUN_TIME = datetime.datetime(2026, 11, 28, 0, 30, tzinfo=UTC)


def hours(low: float, middle: float, high: float) -> list[brief.ForecastHour]:
    """Fourteen forecast hours, 06:00 to 19:00, with the same three levels in each."""
    level = brief.Levels(low=low, middle=middle, high=high)
    return [
        brief.ForecastHour(paris_hour=hour, pickups=level, returns=level) for hour in range(6, 20)
    ]


def facts(**changes: object) -> brief.BriefFacts:
    """One station's facts on the night of 28 November 2026; `changes` replace whole parts."""
    whole = brief.BriefFacts(
        clock=brief.ClockFacts(
            run_time=RUN_TIME,
            plan_date=datetime.date(2026, 11, 28),
            day_type="saturday",
            is_public_holiday=False,
            is_school_holiday=True,
        ),
        station=brief.StationFacts(
            station_id=210583589,
            name="Jacques Bonsergent - Saint-Martin",
            area_name="Paris 10e Arrondissement",
            latitude=48.87106,
            longitude=2.36086,
            docks=30,
            count_at_0130=24,
        ),
        neighbours=[
            brief.Neighbour(station_id=11, name="Lancry - Valmy", distance_m=142.4, is_shut=True),
            brief.Neighbour(
                station_id=12, name="Magenta - Lancry", distance_m=287.9, is_shut=False
            ),
        ],
        shut_nearby=[
            brief.ShutStation(
                station_id=11,
                name="Lancry - Valmy",
                distance_m=142.4,
                shut_since=datetime.datetime(2026, 11, 27, 18, 15, tzinfo=UTC),
            ),
            brief.ShutStation(station_id=13, name="République", distance_m=512.0, shut_since=None),
        ],
        weather=brief.WeatherFacts(
            point=4,
            fetched_at=datetime.datetime(2026, 11, 27, 23, 50, tzinfo=UTC),
            hours=[
                brief.WeatherHour(
                    paris_hour=6, weather_code=61, rain_mm=0.4, temperature_c=7.26, wind_kmh=12.0
                ),
                brief.WeatherHour(
                    paris_hour=7, weather_code=3, rain_mm=0.0, temperature_c=7.9, wind_kmh=14.5
                ),
            ],
        ),
        forecast=hours(1.24, 3.5, 6.0),
        draft=brief.DraftFacts(
            target=20,
            good_low=17,
            good_high=23,
            draft_move=-4,
            draft_rule="aim at the middle of the good range",
            turned_away_at_count=5.31,
            turned_away_at_target=3.08,
            anchor_drain_more=27,
            anchor_fill_more=3,
        ),
        same_weekdays=[
            brief.PastDay(
                day=datetime.date(2026, 11, 21),
                pickups=88.2,
                returns=107.0,
                hidden_hours=1,
                forecast_pickups=80.5,
                forecast_returns=90.0,
            ),
            brief.PastDay(
                day=datetime.date(2026, 11, 14),
                pickups=71.0,
                returns=69.5,
                hidden_hours=0,
                forecast_pickups=None,
                forecast_returns=None,
            ),
        ],
        misses=[
            brief.ForecastMiss(
                target="pickups", hours=98, mean_actual=5.1, mean_forecast=4.4, mean_abs_miss=1.9
            ),
            brief.ForecastMiss(
                target="returns", hours=96, mean_actual=5.6, mean_forecast=5.9, mean_abs_miss=2.2
            ),
        ],
        last_plan=brief.LastPlan(
            plan_date=datetime.date(2026, 11, 27),
            review="kept",
            final_move=6,
            scores=[
                brief.PlanScoreLine(which="as_it_was", start_count=9, turned_away=11.5),
                brief.PlanScoreLine(which="draft", start_count=15, turned_away=4.0),
                brief.PlanScoreLine(which="final", start_count=15, turned_away=4.0),
                brief.PlanScoreLine(which="perfect", start_count=18, turned_away=2.5),
            ],
        ),
        closures=brief.ClosureRecord(nights=8, stations=122, fine=69, fewer=35, more=18),
    )
    return whole.model_copy(update=changes)


def text(**changes: object) -> str:
    """The brief for `facts(**changes)`."""
    return brief.render_brief(facts(**changes))


def test_the_clock_gives_the_run_time_both_ways_and_the_day_planned() -> None:
    rendered = text()

    assert "Run time: timestamptz '2026-11-28 00:30+00' (01:30 in Paris)" in rendered
    assert "Day planned: Saturday 28 November 2026 (2026-11-28)" in rendered
    assert "Day type: saturday. Public holiday: no. School holiday: yes." in rendered


def test_the_clock_gives_the_planned_hours_as_a_ready_filter_in_utc() -> None:
    """06:00 to 20:00 in Paris is 05:00 to 19:00 UTC in winter; `ts` is the END of an hour."""
    assert (
        "ts > timestamptz '2026-11-28 05:00+00' AND ts <= timestamptz '2026-11-28 19:00+00'"
        in text()
    )


def test_the_planned_hours_follow_summer_time() -> None:
    summer = facts().clock.model_copy(
        update={
            "run_time": datetime.datetime(2027, 6, 11, 23, 30, tzinfo=UTC),
            "plan_date": datetime.date(2027, 6, 12),
        }
    )

    rendered = text(clock=summer)

    assert "Run time: timestamptz '2027-06-11 23:30+00' (01:30 in Paris)" in rendered
    assert (
        "ts > timestamptz '2027-06-12 04:00+00' AND ts <= timestamptz '2027-06-12 18:00+00'"
        in rendered
    )


def test_the_station_part_names_the_place_and_bounds_the_move() -> None:
    rendered = text()

    assert "Jacques Bonsergent - Saint-Martin (station_id 210583589)" in rendered
    assert "Paris 10e Arrondissement" in rendered
    assert "latitude 48.87106, longitude 2.36086" in rendered
    assert "Docks: 30. Bikes at 01:30: 24." in rendered


def test_neighbours_within_300_m_are_listed_with_their_state() -> None:
    rendered = text()

    assert "| 11 | Lancry - Valmy | 142 | shut |" in rendered
    assert "| 12 | Magenta - Lancry | 288 | open |" in rendered


def test_a_station_with_no_neighbour_says_so() -> None:
    assert "No station lies within 300 m." in text(neighbours=[])


def test_shut_stations_nearby_come_with_distance_and_since_when() -> None:
    rendered = text()

    assert "| 11 | Lancry - Valmy | 142 | 2026-11-27 18:15+00 |" in rendered
    assert "| 13 | République | 512 | before the data starts |" in rendered


def test_no_shut_station_nearby_says_so() -> None:
    assert "No station within 600 m is shut at the run time." in text(shut_nearby=[])


def test_the_weather_is_in_words_never_a_bare_code() -> None:
    rendered = text()

    assert "Grid point: 4" in rendered
    assert "fetched at 2026-11-27 23:50+00" in rendered
    assert "| 06:00 | slight rain | 0.4 | 7.3 | 12 |" in rendered
    assert "| 07:00 | overcast | 0.0 | 7.9 | 14 |" in rendered
    assert "| 61 |" not in rendered


def test_a_missing_weather_value_reads_as_not_known() -> None:
    hour = brief.WeatherHour(
        paris_hour=6, weather_code=None, rain_mm=None, temperature_c=None, wind_kmh=None
    )
    weather = facts().weather.model_copy(update={"hours": [hour]})

    assert "| 06:00 | not reported | not known | not known | not known |" in text(weather=weather)


def test_no_weather_forecast_says_so_plainly() -> None:
    weather = brief.WeatherFacts(point=4, fetched_at=None, hours=[])

    assert "No weather forecast fetched before the run time covers these hours." in text(
        weather=weather
    )


def test_the_forecast_shows_each_hour_at_three_levels() -> None:
    rendered = text()

    assert rendered.count("| 1.2 | 3.5 | 6.0 | 1.2 | 3.5 | 6.0 |") == 14
    assert "| 06:00 | 1.2 | 3.5 | 6.0 |" in rendered
    assert "| 19:00 | 1.2 | 3.5 | 6.0 |" in rendered
    assert "low (10%), middle (50%) and high (90%)" in rendered


def test_the_forecast_totals_the_middle_level_only() -> None:
    """Low and high levels don't add up across hours, so only the middle is summed."""
    assert "Middle level, 06:00 to 20:00: 49.0 pick-ups, 49.0 returns." in text()


def test_a_missing_forecast_says_so_plainly() -> None:
    assert "No forecast was saved for this station's hours." in text(forecast=[])


def test_the_draft_states_the_move_in_words_and_its_worth() -> None:
    rendered = text()

    assert "Bikes at 01:30: 24. Target at 06:00: 20. Good range: 17 to 23." in rendered
    assert "Draft move: -4 (take 4 bikes away)." in rendered
    assert "Rule: aim at the middle of the good range." in rendered
    assert "with the 24 bikes it holds now: 5.3." in rendered
    assert "at the target of 20: 3.1." in rendered


def test_a_move_reads_right_in_each_direction() -> None:
    draft = facts().draft

    assert "Draft move: +6 (bring 6 bikes in)." in text(
        draft=draft.model_copy(update={"draft_move": 6})
    )
    assert "Draft move: 0 (no truck)." in text(draft=draft.model_copy(update={"draft_move": 0}))
    assert "Draft move: -1 (take 1 bike away)." in text(
        draft=draft.model_copy(update={"draft_move": -1})
    )


def test_the_two_anchors_are_named_by_what_the_day_does() -> None:
    rendered = text()

    assert "drains more than the forecast says: aim at 27 bikes" in rendered
    assert "fills more than the forecast says: aim at 3 bikes" in rendered


def test_a_draft_value_code_could_not_work_out_reads_as_not_known() -> None:
    draft = facts().draft.model_copy(
        update={"turned_away_at_target": None, "anchor_drain_more": None}
    )

    rendered = text(draft=draft)

    assert "at the target of 20: not known." in rendered
    assert "drains more than the forecast says: not known" in rendered
    assert "None" not in rendered


def test_what_the_forecast_already_knows_is_spelled_out() -> None:
    rendered = text()

    assert "Given to the forecast:" in rendered
    assert "how many stations within 300 m were shut at the run time" in rendered
    assert "Not given to the forecast:" in rendered
    assert "a dead station whose flags are on" in rendered


def test_the_same_weekdays_show_what_happened_next_to_the_forecast() -> None:
    rendered = text()

    assert "The last 2 Saturdays here" in rendered
    assert "| 2026-11-21 | 88.2 | 107.0 | 1 | 80.5 | 90.0 |" in rendered
    assert "| 2026-11-14 | 71.0 | 69.5 | 0 | none saved | none saved |" in rendered


def test_one_same_weekday_is_not_called_the_last_1_saturdays() -> None:
    assert "The last Saturday here" in text(same_weekdays=facts().same_weekdays[:1])


def test_no_same_weekday_says_so_plainly() -> None:
    assert "No earlier Saturday is in the data for this station." in text(same_weekdays=[])


def test_the_forecasts_misses_give_the_size_and_the_direction() -> None:
    rendered = text()

    assert (
        "Pick-ups, 98 hours scored: 5.1 an hour happened, 4.4 an hour were forecast. "
        "The forecast was off by 1.9 an hour on average."
    ) in rendered
    assert "Returns, 96 hours scored: 5.6 an hour happened, 5.9 an hour were forecast." in rendered


def test_no_scored_forecast_says_so_plainly() -> None:
    assert "No forecast for this station has been scored in the 7 days before the run." in text(
        misses=[]
    )


def test_the_last_plan_shows_each_start_count_and_its_riders_turned_away() -> None:
    rendered = text()

    assert "The plan for 2026-11-27 (review: kept, final move +6)" in rendered
    assert "| as it was, no truck | 9 | 11.5 |" in rendered
    assert "| the draft | 15 | 4.0 |" in rendered
    assert "| the final plan | 15 | 4.0 |" in rendered
    assert "| the best start count, known only afterwards | 18 | 2.5 |" in rendered


def test_no_scored_plan_says_so_plainly() -> None:
    assert "No earlier plan for this station has been scored yet." in text(last_plan=None)


def test_past_closures_say_how_many_nearby_stations_needed_what() -> None:
    assert (
        "122 station-nights over 8 nights with a shut station within 300 m: 69 fine with the "
        "draft, 35 needed fewer bikes, 18 needed more bikes."
    ) in text()


def test_no_scored_closure_night_says_so_plainly() -> None:
    assert "No night with a shut station within 300 m has been scored yet." in text(closures=None)


def test_the_brief_never_shows_a_python_none_or_nan() -> None:
    rendered = text()

    assert "None" not in rendered
    assert " nan " not in rendered.lower()


def test_the_brief_has_every_part_in_the_order_the_design_lists() -> None:
    rendered = text()
    headings = [
        "## The clock",
        "## The station",
        "## Its neighbours",
        "## Its weather",
        "## The forecast",
        "## The draft",
        "## Two anchors",
        "## What the forecast already knows",
        "## The track record",
    ]

    places = [rendered.index(heading) for heading in headings]

    assert places == sorted(places)
