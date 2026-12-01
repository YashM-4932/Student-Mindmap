"""Small curated concept taxonomy for the JEE Main demo: subject → chapter → topic → subtopics."""

TAXONOMY = {
    "Mathematics": {
        "Integral Calculus": {
            "Integration": ["Integration by Parts", "Substitution"],
            "Definite Integrals": ["Properties of Definite Integrals", "Area Under Curves"],
        },
        "Differential Calculus": {
            "Limits": ["L'Hospital's Rule", "Standard Limits"],
            "Application of Derivatives": ["Maxima and Minima", "Monotonicity"],
        },
        "Algebra": {
            "Complex Numbers": ["Modulus and Argument", "Roots of Unity"],
            "Probability": ["Conditional Probability", "Binomial Distribution"],
        },
        "Coordinate Geometry": {
            "Conic Sections": ["Parabola", "Ellipse"],
            "Straight Lines": ["Distance and Angles"],
        },
        "Vectors and 3D Geometry": {
            "Vector Algebra": ["Dot and Cross Product"],
            "3D Geometry": ["Lines and Planes"],
        },
    },
    "Physics": {
        "Mechanics": {
            "Laws of Motion": ["Friction", "Constraint Motion"],
            "Rotational Motion": ["Moment of Inertia", "Rolling"],
        },
        "Electromagnetism": {
            "Electrostatics": ["Gauss's Law", "Capacitors"],
            "Current Electricity": ["Kirchhoff's Laws"],
            "Magnetism": ["Biot-Savart Law"],
        },
        "Modern Physics": {
            "Photoelectric Effect": ["Einstein's Equation"],
            "Nuclei": ["Radioactive Decay"],
        },
        "Optics": {
            "Ray Optics": ["Lenses and Mirrors"],
            "Wave Optics": ["Young's Double Slit"],
        },
        "Thermodynamics": {
            "Laws of Thermodynamics": ["First Law", "Carnot Engine"],
        },
    },
    "Chemistry": {
        "Physical Chemistry": {
            "Chemical Kinetics": ["Rate Laws"],
            "Electrochemistry": ["Nernst Equation"],
            "Chemical Equilibrium": ["Le Chatelier's Principle"],
        },
        "Organic Chemistry": {
            "Reaction Mechanisms": ["SN1 and SN2", "Electrophilic Addition"],
            "Carbonyl Compounds": ["Aldol and Cannizzaro"],
        },
        "Inorganic Chemistry": {
            "Chemical Bonding": ["Hybridisation", "Molecular Orbital Theory"],
            "Coordination Compounds": ["Isomerism", "Crystal Field Theory"],
            "Periodic Table": ["Periodic Trends"],
        },
    },
}
