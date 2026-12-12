def post_query(post) -> str:
    return "{title}\nTopic: {topic}\n{content}".format(**post)


def recipient_document(profile) -> str:
    return "{company_name}\nIndustry: {industry_category}\n{interest_manifesto}".format(**profile)
