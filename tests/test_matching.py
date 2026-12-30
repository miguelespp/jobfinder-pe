import unittest
from datetime import datetime, timedelta, timezone

from matching import (
    DEFAULT_PROFILE,
    MatchingProfile,
    detect_role,
    detect_technologies,
    infer_experience,
    profile_from_dict,
    profile_to_dict,
    score_offer,
)


NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def offer(**values):
    job = {
        "title": "Desarrollador",
        "description": "",
        "technologies": [],
        "location": "Lima, Perú",
        "remote_type": "Híbrido",
        "posted_at": "2026-12-21T12:00:00Z",
        "salary": None,
    }
    job.update(values)
    return job


class JobMatchingScoreTests(unittest.TestCase):
    def test_full_stack_laravel_php_vue_is_a_strong_match(self):
        result = score_offer(offer(
            title="Full Stack Developer Junior",
            technologies=["Laravel", "PHP", "Vue.js", "Laravel"],
        ), now=NOW)
        self.assertGreaterEqual(result["match_score"], 75)
        self.assertEqual(result["experience_level"], "Junior")
        self.assertEqual(result["score_breakdown"]["technologies"], 20)

    def test_backend_python_gets_a_relevant_score(self):
        result = score_offer(offer(title="Backend Developer Junior", technologies=["Python"]), now=NOW)
        self.assertGreaterEqual(result["match_score"], 60)
        self.assertEqual(result["score_breakdown"]["role"], 25)

    def test_accounting_offer_scores_low(self):
        result = score_offer(offer(title="Asistente de contabilidad", technologies=[]), now=NOW)
        self.assertLess(result["match_score"], 50)
        self.assertEqual(result["match_label"], "Baja coincidencia")

    def test_missing_salary_does_not_remove_or_reduce_offer(self):
        with_salary = score_offer(offer(title="Backend Junior", technologies=["Python"], salary="S/ 4,000"), now=NOW)
        without_salary = score_offer(offer(title="Backend Junior", technologies=["Python"], salary=None), now=NOW)
        self.assertEqual(with_salary["match_score"], without_salary["match_score"])

    def test_missing_date_has_only_small_recency_penalty(self):
        missing_date = score_offer(offer(title="Backend Junior", technologies=["Python"], posted_at=""), now=NOW)
        fresh_date = score_offer(offer(title="Backend Junior", technologies=["Python"]), now=NOW)
        self.assertEqual(missing_date["score_breakdown"]["recency"], 3)
        self.assertLessEqual(fresh_date["match_score"] - missing_date["match_score"], 2)

    def test_senior_scores_below_equivalent_junior(self):
        junior = score_offer(offer(title="Backend Developer Junior", technologies=["Python"]), now=NOW)
        senior = score_offer(offer(title="Backend Developer Senior", technologies=["Python"]), now=NOW)
        self.assertLess(senior["match_score"], junior["match_score"])

    def test_semi_senior_is_supported_and_duplicate_technology_counts_once(self):
        result = score_offer(offer(
            title="Frontend Semi Senior",
            technologies='["React", "React"]',
        ), now=NOW)
        self.assertEqual(result["experience_level"], "Semi Senior")
        self.assertEqual(result["score_breakdown"]["technologies"], 7)

    def test_publication_age_bands(self):
        seven_days = score_offer(offer(posted_at=(NOW - timedelta(days=7)).isoformat()), now=NOW)
        fifteen_days = score_offer(offer(posted_at=(NOW - timedelta(days=15)).isoformat()), now=NOW)
        self.assertEqual(seven_days["score_breakdown"]["recency"], 3)
        self.assertEqual(fifteen_days["score_breakdown"]["recency"], 1)

    def test_custom_profile_round_trips_and_changes_score(self):
        custom = profile_from_dict({
            "technologies": ["Go"],
            "roles": ["Data Engineer"],
            "preferred_country": "Perú",
            "preferred_city": "Arequipa",
            "weights": {
                "technologies": 50,
                "role": 20,
                "experience": 15,
                "location_modality": 10,
                "recency": 5,
            },
        })
        self.assertEqual(profile_from_dict(profile_to_dict(custom)), custom)
        result = score_offer(offer(
            title="Data Engineer Junior",
            technologies=["Go"],
            location="Arequipa, Perú",
        ), profile=custom, now=NOW)
        self.assertEqual(result["score_breakdown"]["technologies"], 50)
        self.assertEqual(result["score_breakdown"]["role"], 20)
        self.assertNotEqual(custom, DEFAULT_PROFILE)

    def test_invalid_weight_total_falls_back_to_default_profile(self):
        profile = profile_from_dict({
            "technologies": ["Python"],
            "roles": ["Backend"],
            "preferred_country": "Perú",
            "preferred_city": "Lima",
            "weights": {"technologies": 40, "role": 25, "experience": 20, "location_modality": 10, "recency": 10},
        })
        self.assertEqual(profile, DEFAULT_PROFILE)

    def test_custom_technologies_are_detected_as_whole_names(self):
        wanted = ("Docker", "TypeScript", "Java", "C#", "C", ".NET", "Next.js")
        self.assertEqual(
            detect_technologies("Docker, TypeScript, C#, ASP.NET y NextJS", wanted),
            ["Docker", "TypeScript", "C#", ".NET", "Next.js"],
        )
        self.assertEqual(detect_technologies("JavaScript y C++", wanted), [])

    def test_technology_spellings_are_not_duplicated(self):
        self.assertEqual(detect_technologies("VueJS y Node", ("Vue", "Node.js")), ["Vue", "Node.js"])

    def test_ordinary_words_are_not_internships(self):
        for text in ("Empresa internacional", "Aplicar buenas prácticas", "Cliente interno"):
            with self.subTest(text=text):
                self.assertEqual(infer_experience(offer(description=text)), "No indicado")

    def test_real_internships_are_still_detected(self):
        for values in (
            {"title": "Practicante de sistemas"}, {"title": "Prácticas - Backend"},
            {"title": "Software Intern"}, {"description": "Prácticas pre profesionales"},
        ):
            with self.subTest(values=values):
                self.assertEqual(infer_experience(offer(**values)), "Practicante")

    def test_custom_roles_are_detected_and_scored(self):
        profile = MatchingProfile(roles=("Data Engineer", "fullstack"))
        self.assertEqual(detect_role("Data Engineer", "Apoyo al backend", profile.roles), "Data Engineer")
        self.assertEqual(detect_role("Desarrollador Full Stack", "", profile.roles), "Full Stack")
        for title in ("Backend Data Engineer", "Desarrollador Full Stack"):
            with self.subTest(title=title):
                self.assertEqual(score_offer(offer(title=title), profile, NOW)["score_breakdown"]["role"], 25)


if __name__ == "__main__":
    unittest.main()
