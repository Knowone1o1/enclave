// Reads today's numbers on the watch into one day summary (docs/GARMIN_WIDGET.md, version 1).
// Every API is checked with `has` first; a value the watch can't give is left out, never 0.
import Toybox.Activity;
import Toybox.ActivityMonitor;
import Toybox.Lang;
import Toybox.Math;
import Toybox.SensorHistory;
import Toybox.Time;
import Toybox.Time.Gregorian;
import Toybox.UserProfile;

(:background)
module Collect {
    function today() as Dictionary {
        var now = Time.now();
        var midnight = Time.today();
        var since = new Time.Duration(now.value() - midnight.value());
        var day = { "date" => date(now) };

        var info = ActivityMonitor.getInfo();
        if (info.steps != null) {
            day["steps"] = info.steps;
        }
        if (info has :activeMinutesDay && info.activeMinutesDay != null) {
            day["vigorous_min"] = info.activeMinutesDay.vigorous;
            day["moderate_min"] = info.activeMinutesDay.moderate;
        }

        var profile = UserProfile.getProfile();
        if (profile has :restingHeartRate && profile.restingHeartRate != null
                && profile.restingHeartRate > 0) {
            day["resting_hr"] = profile.restingHeartRate;
        }

        if (Toybox has :SensorHistory) {
            if (SensorHistory has :getBodyBatteryHistory) {
                var bb = SensorHistory.getBodyBatteryHistory({ :period => since });
                if (bb.getMin() != null) { day["body_battery_low"] = bb.getMin().toNumber(); }
                if (bb.getMax() != null) { day["body_battery_high"] = bb.getMax().toNumber(); }
            }
            if (SensorHistory has :getStressHistory) {
                var it = SensorHistory.getStressHistory({ :period => since });
                var sum = 0.0;
                var n = 0;
                var s = it.next();
                while (s != null) {
                    if (s.data != null) { sum += s.data; n += 1; }
                    s = it.next();
                }
                if (n > 0) { day["stress_avg"] = Math.round(sum / n).toNumber(); }
            }
        }

        // the last activity that started today (UserActivity has no average heart rate, so
        // workout_hr is left out)
        if (UserProfile has :getUserActivityHistory) {
            var hist = UserProfile.getUserActivityHistory();
            var last = null;
            var a = hist.next();
            while (a != null) {
                if (a.startTime != null && a.startTime.value() >= midnight.value()
                        && (last == null || a.startTime.value() > last.startTime.value())) {
                    last = a;
                }
                a = hist.next();
            }
            if (last != null) {
                day["workout_type"] = sport(last.type);
                if (last.duration != null) {
                    day["workout_min"] = Math.round(last.duration.value() / 60.0).toNumber();
                }
                if (last.distance != null) {
                    day["workout_km"] = Math.round(last.distance / 10.0) / 100.0; // metres -> km
                }
            }
        }
        return day;
    }

    function sport(t) as String {
        if (t == Activity.SPORT_RUNNING) { return "running"; }
        if (t == Activity.SPORT_CYCLING) { return "cycling"; }
        if (t == Activity.SPORT_WALKING) { return "walking"; }
        if (t == Activity.SPORT_SWIMMING) { return "swimming"; }
        if (t == Activity.SPORT_HIKING) { return "hiking"; }
        if (t == Activity.SPORT_TRAINING) { return "training"; }
        return "other";
    }

    // "2026-11-25" in the watch's local time
    function date(m as Time.Moment) as String {
        var g = Gregorian.info(m, Time.FORMAT_SHORT);
        return Lang.format("$1$-$2$-$3$", [g.year, g.month.format("%02d"), g.day.format("%02d")]);
    }

    // "08:12"
    function clock(m as Time.Moment) as String {
        var g = Gregorian.info(m, Time.FORMAT_SHORT);
        return Lang.format("$1$:$2$", [g.hour.format("%02d"), g.min.format("%02d")]);
    }
}
