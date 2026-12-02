"""Small curated concept taxonomy for the JEE Main demo: subject → chapter → topic → subtopics.

Every node has a stable ``id`` and a list of ``aliases``. Memory is keyed on ids (see
``app.data.concepts``), never on display names, so:

  * renaming a node: change its name and keep the id; add the old name to ``aliases`` so old
    papers that still use it keep resolving to the same node;
  * an id must never change or be reused once students have memory under it;
  * aliases are matched case- and punctuation-insensitively ("IBP", "integration by parts",
    "Integration-By-Parts" are all the same), within the node's parent.

Subjects are the fixed ``Subject`` enum values and serve as their own ids.

``TAXONOMY`` (plain names, the old shape) is derived from ``CONCEPTS`` for callers that only
need names: the mindmap layout, the paper-import taxonomy endpoint and the sample generator.
"""

from typing import Dict, List, NamedTuple, Tuple


class Node(NamedTuple):
    id: str
    name: str
    aliases: Tuple[str, ...] = ()
    children: Tuple["Node", ...] = ()


def N(id: str, name: str, *aliases: str, children: List[Node] = ()) -> Node:  # noqa: A002
    return Node(id, name, tuple(aliases), tuple(children))


CONCEPTS: Dict[str, List[Node]] = {
    "Mathematics": [
        N("integral-calculus", "Integral Calculus", "Integrals", children=[
            N("integration", "Integration", "Indefinite Integration", "Indefinite Integrals", children=[
                N("integration-by-parts", "Integration by Parts", "IBP", "By Parts"),
                N("substitution", "Substitution", "Integration by Substitution", "u-Substitution"),
            ]),
            N("definite-integrals", "Definite Integrals", "Definite Integration", children=[
                N("properties-of-definite-integrals", "Properties of Definite Integrals",
                  "Definite Integral Properties", "King's Property"),
                N("area-under-curves", "Area Under Curves", "Area Under Curve", "Area Between Curves",
                  "Area Under the Curve"),
            ]),
        ]),
        N("differential-calculus", "Differential Calculus", "Differentiation", children=[
            N("limits", "Limits", "Limit", "Limits and Continuity", children=[
                N("lhospitals-rule", "L'Hospital's Rule", "L'Hopital's Rule", "L'Hopital Rule", "L'Hospital Rule",
                  "LHR"),
                N("standard-limits", "Standard Limits", "Standard Limit"),
            ]),
            N("application-of-derivatives", "Application of Derivatives", "Applications of Derivatives", "AOD",
              children=[
                  N("maxima-and-minima", "Maxima and Minima", "Maxima Minima", "Extrema", "Max and Min"),
                  N("monotonicity", "Monotonicity", "Increasing and Decreasing Functions"),
              ]),
        ]),
        N("algebra", "Algebra", children=[
            N("complex-numbers", "Complex Numbers", "Complex Number", children=[
                N("modulus-and-argument", "Modulus and Argument", "Modulus Argument", "Polar Form"),
                N("roots-of-unity", "Roots of Unity", "Cube Roots of Unity", "nth Roots of Unity"),
            ]),
            N("probability", "Probability", children=[
                N("conditional-probability", "Conditional Probability", "Bayes Theorem", "Bayes' Theorem"),
                N("binomial-distribution", "Binomial Distribution", "Binomial Probability"),
            ]),
        ]),
        N("coordinate-geometry", "Coordinate Geometry", "Co-ordinate Geometry", children=[
            N("conic-sections", "Conic Sections", "Conics", children=[
                N("parabola", "Parabola", "Parabolas"),
                N("ellipse", "Ellipse", "Ellipses"),
            ]),
            N("straight-lines", "Straight Lines", "Straight Line", children=[
                N("distance-and-angles", "Distance and Angles", "Distance and Angle"),
            ]),
        ]),
        N("vectors-and-3d-geometry", "Vectors and 3D Geometry", "Vectors and Three Dimensional Geometry",
          "Vector and 3D Geometry", children=[
              N("vector-algebra", "Vector Algebra", "Vectors", children=[
                  N("dot-and-cross-product", "Dot and Cross Product", "Dot Product", "Cross Product",
                    "Scalar and Vector Product", "Dot and Cross Products"),
              ]),
              N("3d-geometry", "3D Geometry", "Three Dimensional Geometry", children=[
                  N("lines-and-planes", "Lines and Planes", "Lines and Planes in 3D"),
              ]),
          ]),
    ],
    "Physics": [
        N("mechanics", "Mechanics", children=[
            N("laws-of-motion", "Laws of Motion", "Newton's Laws of Motion", "NLM", children=[
                N("friction", "Friction"),
                N("constraint-motion", "Constraint Motion", "Constraint Relations", "Constrained Motion"),
            ]),
            N("rotational-motion", "Rotational Motion", "Rotation", "Rotational Dynamics", children=[
                N("moment-of-inertia", "Moment of Inertia", "MOI"),
                N("rolling", "Rolling", "Rolling Motion"),
            ]),
        ]),
        N("electromagnetism", "Electromagnetism", "Electricity and Magnetism", children=[
            N("electrostatics", "Electrostatics", children=[
                N("gausss-law", "Gauss's Law", "Gauss Law"),
                N("capacitors", "Capacitors", "Capacitor", "Capacitance"),
            ]),
            N("current-electricity", "Current Electricity", children=[
                N("kirchhoffs-laws", "Kirchhoff's Laws", "Kirchhoff Laws", "Kirchhoff's Law", "KVL and KCL"),
            ]),
            N("magnetism", "Magnetism", "Magnetic Effects of Current", children=[
                N("biot-savart-law", "Biot-Savart Law", "Biot Savart"),
            ]),
        ]),
        N("modern-physics", "Modern Physics", children=[
            N("photoelectric-effect", "Photoelectric Effect", children=[
                N("einsteins-equation", "Einstein's Equation", "Einstein Photoelectric Equation"),
            ]),
            N("nuclei", "Nuclei", "Nuclear Physics", children=[
                N("radioactive-decay", "Radioactive Decay", "Radioactivity", "Half Life"),
            ]),
        ]),
        N("optics", "Optics", children=[
            N("ray-optics", "Ray Optics", "Geometrical Optics", children=[
                N("lenses-and-mirrors", "Lenses and Mirrors", "Mirrors and Lenses", "Lens and Mirror Formula"),
            ]),
            N("wave-optics", "Wave Optics", children=[
                N("youngs-double-slit", "Young's Double Slit", "YDSE", "Young's Double Slit Experiment"),
            ]),
        ]),
        N("thermodynamics", "Thermodynamics", "Heat and Thermodynamics", children=[
            N("laws-of-thermodynamics", "Laws of Thermodynamics", children=[
                N("first-law", "First Law", "First Law of Thermodynamics"),
                N("carnot-engine", "Carnot Engine", "Carnot Cycle"),
            ]),
        ]),
    ],
    "Chemistry": [
        N("physical-chemistry", "Physical Chemistry", children=[
            N("chemical-kinetics", "Chemical Kinetics", "Kinetics", children=[
                N("rate-laws", "Rate Laws", "Rate Law", "Order of Reaction"),
            ]),
            N("electrochemistry", "Electrochemistry", children=[
                N("nernst-equation", "Nernst Equation"),
            ]),
            N("chemical-equilibrium", "Chemical Equilibrium", "Equilibrium", children=[
                N("le-chateliers-principle", "Le Chatelier's Principle", "Le Chatelier Principle"),
            ]),
        ]),
        N("organic-chemistry", "Organic Chemistry", children=[
            N("reaction-mechanisms", "Reaction Mechanisms", "Organic Reaction Mechanisms", children=[
                N("sn1-and-sn2", "SN1 and SN2", "SN1/SN2", "Nucleophilic Substitution"),
                N("electrophilic-addition", "Electrophilic Addition", "Electrophilic Addition Reactions"),
            ]),
            N("carbonyl-compounds", "Carbonyl Compounds", "Aldehydes and Ketones", children=[
                N("aldol-and-cannizzaro", "Aldol and Cannizzaro", "Aldol Condensation", "Cannizzaro Reaction"),
            ]),
        ]),
        N("inorganic-chemistry", "Inorganic Chemistry", children=[
            N("chemical-bonding", "Chemical Bonding", "Chemical Bonding and Molecular Structure", children=[
                N("hybridisation", "Hybridisation", "Hybridization"),
                N("molecular-orbital-theory", "Molecular Orbital Theory", "MOT"),
            ]),
            N("coordination-compounds", "Coordination Compounds", "Coordination Chemistry", children=[
                N("isomerism", "Isomerism", "Isomerism in Coordination Compounds"),
                N("crystal-field-theory", "Crystal Field Theory", "CFT"),
            ]),
            N("periodic-table", "Periodic Table", "Periodicity", "Classification of Elements", children=[
                N("periodic-trends", "Periodic Trends", "Periodic Properties"),
            ]),
        ]),
    ],
}

TAXONOMY = {
    subject: {ch.name: {tp.name: [st.name for st in tp.children] for tp in ch.children} for ch in chapters}
    for subject, chapters in CONCEPTS.items()
}
