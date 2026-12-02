"""Small curated list of known solution approaches per subtopic (Step 6, optional input).

Gives Claude a shared vocabulary for `approach_used` and a reference for judging
efficiency. Keys match the sample taxonomy's subtopics; unknown subtopics get none.

Each list is ordered fastest-first for a typical JEE question on that subtopic, so the first
entry is the method feedback recommends when rough work shows a slower one. The ranking is a
coaching default, not a rule: a question-specific `better_approach` from the rough-work
analysis takes precedence when it names one of these approaches.
"""

from typing import List, Optional

from app.data.concepts import canonical_subtopic

APPROACHES = {
    # Mathematics
    "Integration by Parts": ["integration_by_parts", "tabular_integration", "substitution_first", "reduction_formula"],
    "Substitution": ["direct_substitution", "trigonometric_substitution", "partial_fractions"],
    "Properties of Definite Integrals": ["king_property_a_plus_b_minus_x", "even_odd_symmetry", "periodicity", "direct_evaluation"],
    "Area Under Curves": ["integrate_in_x", "integrate_in_y", "symmetry_doubling"],
    "L'Hospital's Rule": ["lhospital_rule", "series_expansion", "standard_limits"],
    "Standard Limits": ["standard_limits", "series_expansion", "rationalisation"],
    "Maxima and Minima": ["first_derivative_test", "second_derivative_test", "am_gm_inequality"],
    "Monotonicity": ["derivative_sign_analysis", "graphical_reasoning"],
    "Modulus and Argument": ["polar_form", "argand_geometry", "algebraic_form"],
    "Roots of Unity": ["cube_root_properties", "de_moivre_polar", "factorisation"],
    "Conditional Probability": ["bayes_theorem", "tree_diagram", "direct_counting"],
    "Binomial Distribution": ["binomial_formula", "complement_rule"],
    "Parabola": ["parametric_form", "standard_equation", "tangent_normal_formulas"],
    "Ellipse": ["parametric_form", "standard_equation", "auxiliary_circle"],
    "Distance and Angles": ["distance_formula", "slope_angle_formula", "normal_form"],
    "Dot and Cross Product": ["component_method", "geometric_definition", "scalar_triple_product"],
    "Lines and Planes": ["vector_form", "cartesian_form", "foot_of_perpendicular_formula"],
    # Physics
    "Friction": ["free_body_newton_laws", "energy_method", "limiting_friction_check"],
    "Constraint Motion": ["string_constraint_equation", "virtual_work", "relative_motion"],
    "Moment of Inertia": ["parallel_axis_theorem", "perpendicular_axis_theorem", "direct_integration"],
    "Rolling": ["torque_about_contact_point", "energy_conservation", "translation_plus_rotation_fbd"],
    "Gauss's Law": ["gaussian_surface_symmetry", "direct_coulomb_integration"],
    "Capacitors": ["series_parallel_reduction", "charge_conservation", "energy_formula"],
    "Kirchhoff's Laws": ["loop_law", "node_law", "wheatstone_balance", "symmetry_reduction"],
    "Biot-Savart Law": ["biot_savart_integration", "amperes_law", "standard_results"],
    "Einstein's Equation": ["photoelectric_equation", "stopping_potential_relation", "unit_conversion_ev"],
    "Radioactive Decay": ["exponential_decay_law", "half_life_counting", "activity_relation"],
    "Lenses and Mirrors": ["lens_mirror_formula", "sign_convention", "ray_diagram"],
    "Young's Double Slit": ["fringe_width_formula", "path_difference", "intensity_formula"],
    "First Law": ["first_law_energy_balance", "pv_diagram_area", "process_specific_formulas"],
    "Carnot Engine": ["carnot_efficiency", "entropy_balance"],
    # Chemistry
    "Rate Laws": ["integrated_rate_law", "half_life_method", "initial_rates_method"],
    "Nernst Equation": ["nernst_equation", "equilibrium_constant_relation"],
    "Le Chatelier's Principle": ["qualitative_shift", "reaction_quotient_comparison"],
    "SN1 and SN2": ["mechanism_reasoning", "substrate_nucleophile_analysis"],
    "Electrophilic Addition": ["markovnikov_rule", "carbocation_stability"],
    "Aldol and Cannizzaro": ["alpha_hydrogen_check", "mechanism_reasoning"],
    "Hybridisation": ["steric_number", "vsepr_theory"],
    "Molecular Orbital Theory": ["mo_diagram_filling", "bond_order_formula"],
    "Isomerism": ["counting_rules", "symmetry_analysis"],
    "Crystal Field Theory": ["cfse_calculation", "spectrochemical_series"],
    "Periodic Trends": ["trend_rules", "exceptions_recall"],
}


def approaches_for(subtopic: str) -> List[str]:
    """Curated approaches for a subtopic given by name or alias ([] when not listed)."""
    return APPROACHES.get(canonical_subtopic(subtopic or "")) or []


def preferred(subtopic: str) -> Optional[str]:
    """The curated fastest method for a subtopic, or None when the subtopic is not listed."""
    options = approaches_for(subtopic)
    return options[0] if options else None


def better_approach(subtopic: str, used: Optional[str], suggested: Optional[str] = None) -> Optional[str]:
    """The method to recommend instead of `used`: the analysis's suggestion when it is a known
    approach for the subtopic, else the curated preferred one; None when `used` already is it."""
    options = approaches_for(subtopic)
    pick = suggested if suggested in options else (options[0] if options else None)
    if pick is None or pick == used:
        return None
    return pick
