# pylint: disable=locally-disabled, missing-class-docstring, too-few-public-methods, unused-argument
"""
Filters for ngen models.
"""

import operator
import re
from functools import reduce
from ipaddress import ip_network

import django_filters
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import models
from django_filters import DateFilter, DateFromToRangeFilter
from django.db.models.functions import Length
from netfields import CidrAddressField, InetAddressField
from rest_framework.filters import SearchFilter

from ngen.models import (
    Taxonomy,
    TaxonomyGroup,
    Event,
    Case,
    Feed,
    State,
    Tlp,
    Priority,
    NetworkEntity,
    User,
    CaseTemplate,
    Network,
    Contact,
    Playbook,
    TodoTask,
    AnalyzerMapping,
    Analyzer,
)
from ngen.models.common.mixins import AddressManager


def for_holders_of(request, queryset, *permissions):
    """
    The queryset for a user holding any of the permissions, nothing for the
    rest: the choices of a filter are told to whoever reads its form.
    """
    user = getattr(request, "user", None)
    if user is not None and any(user.has_perm(perm) for perm in permissions):
        return queryset
    return queryset.none()


def own_networks(request):
    """
    The networks the user of the request is a contact of.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return Network.objects.none()
    return Network.objects.of_user(user)


class BaseFilter(django_filters.FilterSet):
    """
    Base filter.
    Allows to filter by:
        - exact id
        - exact created date
        - range created date
        - exact modified date
        - range modified date
    """

    id = django_filters.NumberFilter()

    created = DateFilter(field_name="created", lookup_expr="exact")
    created_range = DateFromToRangeFilter(field_name="created")

    modified = DateFilter(field_name="modified", lookup_expr="exact")
    modified_range = DateFromToRangeFilter(field_name="modified")


class SupernetFilter(django_filters.Filter):
    def filter(self, queryset, value):
        # Get the domain value from the filter
        if value:

            address_manager = AddressManager()

            # Create an address-like object to pass to the parents_of method
            # Assuming you're looking for domain-based parents
            address = Network(
                address_value=value
            )  # You could adjust this based on the value type

            # Call the parents_of method and pass the queryset to filter
            if queryset.exists():
                queryset = address_manager.parents_of(address, queryset)
        return queryset


class SubnetFilter(django_filters.Filter):
    def filter(self, queryset, value):
        # Get the domain value from the filter
        if value:

            address_manager = AddressManager()

            # Create an address-like object to pass to the parents_of method
            # Assuming you're looking for domain-based parents
            address = Network(
                address_value=value
            )  # You could adjust this based on the value type

            # Call the parents_of method and pass the queryset to filter
            if queryset.exists():
                queryset = address_manager.children_of(address, queryset)
        return queryset


class NgenAddressModelFilter(django_filters.FilterSet):
    """
    NgenAddressModel model filter.
    Allows to filter by:
        - cidr (exact)
        - domain (exact)
        - is_subnet_of (net_contained_or_equal)
        - is_subdomain_of (domain_is_equal_or_subdomain_of)
        - is_parent_of (net_contained_or_equal)
        - supernet_of (net_contained_or_equal)
        - subnet_of (net_contained_or_equal)
    """

    cidr = django_filters.CharFilter(field_name="cidr", lookup_expr="exact")
    domain = django_filters.CharFilter(field_name="domain", lookup_expr="exact")

    is_subnet_of = django_filters.CharFilter(
        field_name="cidr", lookup_expr="net_contained_or_equal", label="Is subnet of"
    )
    is_subdomain_of = django_filters.CharFilter(
        field_name="domain", method="domain_is_subdomain_of", label="Is subdomain of"
    )
    supernet_of = SupernetFilter(
        field_name="address", label="Supernet of domain or cidr"
    )
    subnet_of = SubnetFilter(field_name="address", label="Subnet of domain or cidr")

    def domain_is_subdomain_of(self, queryset, name, value):
        """
        Filter by subdomain.
        """
        return queryset.filter(domain__endswith=value)


class TaxonomyFilter(BaseFilter):
    """
    Taxonomy model filter.
    Allows to filter by:
        - name (icontains)
        - slug (icontains)
        - description (icontains)
        - active (exact)
        - type (exact)
        - playbooks (exact)
        - parent (exact, isnull),
        - children (exact, isnull)
        - alias_of (exact, isnull)
        - group (exact, isnull)
        - needs_review (exact)
        - reports (isnull)
    """

    # The choices are what the browsable api lists in its filter form: only
    # for whoever may list them, since the taxonomies are read by roles that
    # read neither the playbooks nor the groups
    playbooks = django_filters.ModelMultipleChoiceFilter(
        queryset=lambda request: for_holders_of(
            request, Playbook.objects.all(), "ngen.view_playbook"
        )
    )
    group = django_filters.ModelChoiceFilter(
        queryset=lambda request: for_holders_of(
            request,
            TaxonomyGroup.objects.all(),
            "ngen.view_taxonomygroup",
            "ngen.view_minified_taxonomygroup",
        )
    )

    class Meta:
        model = Taxonomy
        fields = {
            "name": ["icontains"],
            "slug": ["icontains"],
            "description": ["icontains"],
            "active": ["exact"],
            "type": ["exact"],
            "parent": ["exact", "isnull"],
            "children": ["exact", "isnull"],
            "alias_of": ["exact", "isnull"],
            "group": ["isnull"],
            "needs_review": ["exact"],
            "reports": ["isnull"],
        }


class EventFilter(BaseFilter, NgenAddressModelFilter):
    """
    Event model filter.
    Allows to filter by:
        - date (exact)
        - feed (exact)
        - tlp (exact)
        - priority (exact)
        - taxonomy (exact)
        - parent (exact, isnull)
        - case (exact, isnull)
        - reporter (exact)
        - uuid (exact)
        - inherits NgenAddressModelFilter
        - template_id (exact)
    """

    template_id = django_filters.NumberFilter(
        label="Template id", method="filter_by_template_id"
    )

    def filter_by_template_id(self, queryset, name, value):
        """
        Filter by template id matching the event.
        """
        # maybe we need a refactor here
        # https://stackoverflow.com/questions/62497536/django-manager-queries-dont-work-in-a-chain-of-queries-attributeerror-querys
        case_template = CaseTemplate.objects.filter(id=value).first()
        if case_template:
            filters = {
                "taxonomy": case_template.event_taxonomy,
                "feed": case_template.event_feed,
            }

            if case_template.cidr:
                filters["cidr__net_contained_or_equal"] = ip_network(case_template.cidr)

            if case_template.domain:
                filters["domain__endswith"] = case_template.domain

            return queryset.filter(**filters)

        return queryset.none()

    class Meta:
        model = Event
        fields = {
            "date": ["exact"],
            "feed": ["exact"],
            "tlp": ["exact"],
            "priority": ["exact"],
            "taxonomy": ["exact"],
            "parent": ["exact", "isnull"],
            "case": ["exact", "isnull"],
            "reporter": ["exact"],
            "uuid": ["exact"],
        }


class NetworkAdminEventFilter(EventFilter):
    """
    EventFilter for a network admin: without the reporter, which their
    serializer leaves out and the filter would otherwise confirm, and without
    parent=<id>, which would confirm the event of another network one of
    theirs was merged into; parent__isnull, which tells the merged from the
    top-level ones, stays. Nor by template, which would tell which case
    templates apply to their events. The cases to choose from are the ones
    of their events.
    """

    template_id = None
    case = django_filters.ModelChoiceFilter(
        queryset=lambda request: Case.objects.filter(
            events__network__in=own_networks(request)
        ).distinct()
    )

    class Meta(EventFilter.Meta):
        fields = {
            **{
                k: v
                for k, v in EventFilter.Meta.fields.items()
                if k not in ("reporter", "parent", "case")
            },
            "parent": ["isnull"],
            "case": ["isnull"],
        }


class CaseFilter(BaseFilter):
    """
    Event model filter.
    Allows to filter by:
        - date (exact, range)
        - attend_date (exact, range)
        - solve_date (exact, range)
        - lifecycle (exact)
        - priority (exact)
        - tlp (exact)
        - casetemplate_creator (exact)
        - uuid (exact)
        - parent (exact, isnull)
        - assigned (exact, isnull)
        - state (exact)
        - event cidr (net_contained_or_equal)
        - event domain (endswith)
    """

    date_range = DateFromToRangeFilter(field_name="date")
    attend_date_range = DateFromToRangeFilter(field_name="attend_date")
    solve_date_range = DateFromToRangeFilter(field_name="solve_date")

    event_cidr = django_filters.CharFilter(label="Event cidr", method="filter_by_cidr")
    event_domain = django_filters.CharFilter(
        label="Event domain", method="filter_by_domain"
    )

    def filter_by_cidr(self, queryset, name, value):
        """
        Filter by cidr.
        """
        return queryset.filter(events__cidr__net_contained_or_equal=value)

    def filter_by_domain(self, queryset, name, value):
        """
        Filter by domain, matches a domain or subdomains.
        """
        return queryset.filter(events__domain__endswith=value)

    class Meta:
        model = Case
        fields = {
            "date": ["exact"],
            "attend_date": ["exact"],
            "solve_date": ["exact"],
            "lifecycle": ["exact"],
            "priority": ["exact"],
            "tlp": ["exact"],
            "casetemplate_creator": ["exact"],
            "uuid": ["exact"],
            "parent": ["exact", "isnull"],
            "assigned": ["exact", "isnull"],
            "state": ["exact"],
        }


class NetworkAdminCaseFilter(CaseFilter):
    """
    CaseFilter for a network admin: the address filters only match the
    events of their own networks. In a case shared with another network a
    hit on a foreign address would confirm an address they must not see.
    Both conditions go in one filter() call so they apply to the same event.
    """

    def filter_by_own_events(self, queryset, **lookup):
        """
        Filter by the events of the networks of the user only.
        """
        return queryset.filter(
            events__network__contacts__users=self.request.user, **lookup
        )

    def filter_by_cidr(self, queryset, name, value):
        """
        Filter by cidr, among the events of the user.
        """
        return self.filter_by_own_events(
            queryset, events__cidr__net_contained_or_equal=value
        )

    def filter_by_domain(self, queryset, name, value):
        """
        Filter by domain or subdomains, among the events of the user.
        """
        return self.filter_by_own_events(queryset, events__domain__endswith=value)

    class Meta(CaseFilter.Meta):
        # Nor by whom the case is assigned to or created by, nor by the case
        # of another network it was merged into: their serializer leaves them
        # out. parent__isnull, which tells the merged from the top-level, stays
        fields = {
            **{
                k: v
                for k, v in CaseFilter.Meta.fields.items()
                if k not in ("assigned", "casetemplate_creator", "parent")
            },
            "parent": ["isnull"],
        }


class FeedFilter(BaseFilter):
    """
    Feed model filter.
    Allows to filter by:
        - name (icontains)
        - slug (icontains)
        - description (icontains)
        - active (exact)
    """

    class Meta:
        model = Feed
        fields = {
            "name": ["icontains"],
            "slug": ["icontains"],
            "description": ["icontains"],
            "active": ["exact"],
        }


class TlpFilter(BaseFilter):
    """
    Tlp model filter.
    Allows to filter by:
        - when (icontains)
        - why (icontains)
        - information (icontains)
        - description (icontains)
        - encrypt (exact)
        - name (icontains)
        - slug (icontains)
        - code (exact)
    """

    class Meta:
        model = Tlp
        fields = {
            "when": ["icontains"],
            "why": ["icontains"],
            "information": ["icontains"],
            "description": ["icontains"],
            "encrypt": ["exact"],
            "name": ["icontains"],
            "slug": ["icontains"],
            "code": ["exact"],
        }


class PriorityFilter(BaseFilter):
    """
    Priority model filter.
    Allows to filter by:
        - name (icontains)
        - slug (icontains)
        - severity (exact)
        - attend_time (exact)
        - solve_time (exact)
        - notification_amount (exact)
    """

    class Meta:
        model = Priority
        fields = {
            "name": ["icontains"],
            "slug": ["icontains"],
            "severity": ["exact"],
            "attend_time": ["exact"],
            "solve_time": ["exact"],
            "notification_amount": ["exact"],
        }


class UserFilter(BaseFilter):
    """
    User model filter.
    Allows to filter by:
        - username (icontains)
        - email (icontains)
        - first_name (icontains)
        - last_name (icontains)
        - is_superuser (exact)
        - is_staff (exact)
        - is_active (exact)
        - date_joined (exact)
        - last_login (exact)
    """

    class Meta:
        model = User
        fields = {
            "username": ["icontains"],
            "email": ["icontains"],
            "first_name": ["icontains"],
            "last_name": ["icontains"],
            "is_superuser": ["exact"],
            "is_staff": ["exact"],
            "is_active": ["exact"],
            "date_joined": ["exact"],
            "last_login": ["exact"],
        }


class CaseTemplateFilter(BaseFilter, NgenAddressModelFilter):
    """
    Template model filter.
    Allows to filter by:
        - case_lifecycle (exact)
        - active (exact)
        - event_taxonomy (exact)
        - event_feed (exact)
        - case_tlp (exact)
        - case_state (exact)
        - case_priority (exact)
        - inherits NgenAddressModelFilter
    """

    class Meta:
        model = CaseTemplate
        fields = {
            "address_value": ["icontains"],
            "case_lifecycle": ["exact"],
            "active": ["exact"],
            "event_taxonomy": ["exact"],
            "event_feed": ["exact"],
            "case_tlp": ["exact"],
            "case_state": ["exact"],
            "case_priority": ["exact"],
        }


class NetworkFilter(BaseFilter, NgenAddressModelFilter):
    """
    Network model filter.
    Allows to filter by:
        - active (exact)
        - type (exact)
        - network_entity (exact)
        - contacts (exact)
        - parent (exact, isnull)
        - children (exact, isnull)
        - inherits NgenAddressModelFilter
    """

    class Meta:
        model = Network
        fields = {
            "active": ["exact"],
            "type": ["exact"],
            "network_entity": ["exact"],
            "contacts": ["exact"],
            "parent": ["exact", "isnull"],
            "children": ["exact", "isnull"],
        }


class NetworkAdminNetworkFilter(NetworkFilter):
    """
    NetworkFilter for a network admin: the tree of networks is shared, so
    the parent and the children they filter by are their own networks only.
    The id of the network of another contact matches nothing, as an id that
    does not exist, and so does not confirm where it hangs in the tree: a
    network of theirs under the network of another contact is a top-level
    one to them, as their serializer tells it.
    """

    # The choices are what the browsable api lists in its filter form: the
    # contacts and the entities of their networks, not every one there is
    contacts = django_filters.ModelMultipleChoiceFilter(
        queryset=lambda request: Contact.objects.filter(
            networks__in=own_networks(request)
        ).distinct()
    )
    network_entity = django_filters.ModelChoiceFilter(
        queryset=lambda request: NetworkEntity.objects.filter(
            networks__in=own_networks(request)
        ).distinct()
    )
    parent = django_filters.NumberFilter(method="filter_by_own_parent")
    parent__isnull = django_filters.BooleanFilter(method="filter_by_own_parent_isnull")
    children = django_filters.NumberFilter(method="filter_by_own_child")
    children__isnull = django_filters.BooleanFilter(
        method="filter_by_own_children_isnull"
    )

    def own_networks(self):
        return Network.objects.of_user(self.request.user)

    def filter_by_own_parent(self, queryset, name, value):
        """
        Filter by a parent that is a network of the user.
        """
        return queryset.filter(parent__in=self.own_networks().filter(pk=value))

    def filter_by_own_parent_isnull(self, queryset, name, value):
        """
        Filter by hanging from a network of the user, or from none of them.
        """
        if value:
            return queryset.exclude(parent__in=self.own_networks())
        return queryset.filter(parent__in=self.own_networks())

    def filter_by_own_child(self, queryset, name, value):
        """
        Filter by a child that is a network of the user.
        """
        return queryset.filter(children__in=self.own_networks().filter(pk=value))

    def filter_by_own_children_isnull(self, queryset, name, value):
        """
        Filter by having children among the networks of the user, or none.
        """
        with_own_children = Network.objects.filter(
            children__in=self.own_networks()
        ).values("pk")
        if value:
            return queryset.exclude(pk__in=with_own_children)
        return queryset.filter(pk__in=with_own_children)

    class Meta(NetworkFilter.Meta):
        fields = {
            k: v
            for k, v in NetworkFilter.Meta.fields.items()
            if k not in ("parent", "children", "contacts", "network_entity")
        }


class ContactFilter(BaseFilter):
    """
    Contact model filter.
    Allows to filter by:
        - name (icontains)
        - username (icontains)
        - type (exact)
        - role (exact)
        - priority (exact)
        - network_id (exact)
    """

    network_id = django_filters.NumberFilter(field_name="networks__id")

    class Meta:
        model = Contact
        fields = {
            "name": ["icontains"],
            "username": ["icontains"],
            "type": ["exact"],
            "role": ["exact"],
            "priority": ["exact"],
        }


class NetworkAdminContactFilter(ContactFilter):
    """
    ContactFilter for a network admin: filtering by network only matches
    the networks of the user, so that the id of a network of another
    contact cannot be tied to a contact they share.
    """

    network_id = django_filters.NumberFilter(method="filter_by_own_network")

    def filter_by_own_network(self, queryset, name, value):
        """
        Filter by a network of the user. Both conditions go in one filter()
        call so they apply to the same network.
        """
        return queryset.filter(
            networks__id=value, networks__contacts__users=self.request.user
        )


class PlaybookFilter(BaseFilter):
    """
    Playbook model filter.
    Allows to filter by:
        - name (icontains)
        - taxonomy (exact)
    """

    class Meta:
        model = Playbook
        fields = {
            "name": ["icontains"],
            "taxonomy": ["exact"],
        }


class TodoTaskFilter(BaseFilter):
    """
    TodoTask model filter.
    Allows to filter by:
        - event (exact)
        - task (exact)
        - task playbook (exact)
        - completed (exact)
        - assigned_to (exact)
    """

    class Meta:
        model = TodoTask
        fields = {
            "event": ["exact"],
            "task": ["exact"],
            "task__playbook": ["exact"],
            "completed": ["exact"],
            "assigned_to": ["exact"],
        }


class StateFilter(BaseFilter):
    """
    State model filter.
    Allows to filter by:
        - slug (icontains)
        - name (icontains)
        - blocked (exact)
        - attended (exact)
        - solved (exact)
        - active (exact)
        - description (icontains)
        - children (exact, isnull)
    """

    class Meta:
        model = State
        fields = {
            "slug": ["icontains"],
            "name": ["icontains"],
            "blocked": ["exact"],
            "attended": ["exact"],
            "solved": ["exact"],
            "active": ["exact"],
            "description": ["icontains"],
            "children": ["exact", "isnull"],
        }


class NetworkEntityFilter(BaseFilter):
    """
    Network Entity model filter.
    Allows to filter by:
        - name (icontains)
        - slug (icontains)
        - active (exact)
        - networks (exact)
        - network_id (exact)
    """

    network_id = django_filters.NumberFilter(field_name="networks__id")

    class Meta:
        model = NetworkEntity
        fields = {
            "name": ["icontains"],
            "slug": ["icontains"],
            "active": ["exact"],
            "networks": ["exact"],
        }


class NetworkAdminNetworkEntityFilter(NetworkEntityFilter):
    """
    NetworkEntityFilter for a network admin: filtering by network only
    matches the networks of the user, so that the id of a network of
    another contact cannot be tied to one of their entities.
    """

    networks = django_filters.NumberFilter(method="filter_by_own_network")
    network_id = django_filters.NumberFilter(method="filter_by_own_network")

    def filter_by_own_network(self, queryset, name, value):
        """
        Filter by a network of the user. Both conditions go in one filter()
        call so they apply to the same network.
        """
        return queryset.filter(
            networks__id=value, networks__contacts__users=self.request.user
        )


class AnalyzerFilter(BaseFilter):
    """
    Analyzer model filter.
    """

    class Meta:
        model = Analyzer
        fields = {
            "name": ["icontains"],
            "type": ["exact"],
            "enabled": ["exact"],
        }


class AnalyzerMappingFilter(BaseFilter):
    """
    AnalyzerMapping model filter.
    """

    class Meta:
        model = AnalyzerMapping
        fields = {
            "mapping_to": ["icontains"],
            "mapping_from__name": ["icontains"],
            "analyzer__type": ["exact"],
            "analyzer__name": ["icontains"],
        }


class NgenSearchFilter(SearchFilter):
    """
    SearchFilter with an optional literal mode (?search_mode=exact).
    The default mode keeps the DRF behaviour (icontains on every field).
    In exact mode every term must still match some search field, but:
        - cidr fields: exact network match, only when the term is an IP or CIDR
        - domain and address_value fields: case-insensitive equality
        - uuid and integer fields: exact match, only when the term is a valid value
        - text fields: whole word match (an IP term only matches whole IPs)
    """

    mode_param = "search_mode"
    exact_mode = "exact"

    def is_exact(self, request):
        return request.query_params.get(self.mode_param) == self.exact_mode

    def filter_queryset(self, request, queryset, view):
        if not self.is_exact(request):
            return super().filter_queryset(request, queryset, view)

        search_fields = self.get_search_fields(view, request)
        search_terms = [term for term in self.get_search_terms(request) if term]
        if not search_fields or not search_terms:
            return queryset

        fields = [self.get_model_field(str(name), queryset) for name in search_fields]
        conditions = []
        for term in search_terms:
            term_conditions = [
                condition
                for condition in (
                    self.exact_condition(name, field, term) for name, field in fields
                )
                if condition is not None
            ]
            if not term_conditions:
                return queryset.none()
            conditions.append(reduce(operator.or_, term_conditions))

        base = queryset
        queryset = queryset.filter(reduce(operator.and_, conditions))
        if self.must_call_distinct(queryset, search_fields):
            queryset = queryset.filter(pk=models.OuterRef("pk"))
            queryset = base.filter(models.Exists(queryset))
        return queryset

    def get_model_field(self, field_name, queryset):
        """
        Returns (field_name, model field) following the relations of the path.
        """
        if field_name[0] in self.lookup_prefixes:
            field_name = field_name[1:]
        opts = queryset.model._meta
        field = None
        for part in field_name.split("__"):
            try:
                field = opts.get_field(opts.pk.name if part == "pk" else part)
            except FieldDoesNotExist:
                return field_name, None
            if field.is_relation and hasattr(field, "path_infos"):
                opts = field.path_infos[-1].to_opts
        return field_name, field

    @staticmethod
    def parse_network(term):
        try:
            return ip_network(term, strict=False)
        except ValueError:
            return None

    def exact_condition(self, field_name, field, term):
        if isinstance(field, (CidrAddressField, InetAddressField)):
            network = self.parse_network(term)
            return models.Q(**{field_name: str(network)}) if network else None
        if isinstance(field, (models.UUIDField, models.IntegerField)):
            try:
                value = field.to_python(term)
            except ValidationError:
                return None
            return models.Q(**{field_name: value})
        if field_name.split("__")[-1] in ("domain", "address_value"):
            return models.Q(**{f"{field_name}__iexact": term})
        return models.Q(**{f"{field_name}__iregex": self.word_regex(term)})

    def word_regex(self, term):
        """
        Postgres regex matching the term as a whole word. For IP terms the dot
        is also a word character, so 163.10.34.15 does not match 163.10.34.155.
        """
        network = self.parse_network(term)
        word = r"\w"
        if network is not None:
            word = r"[\w.:]" if network.version == 6 else r"[\w.]"
        pattern = re.escape(term)
        if network is not None or re.match(r"\w", term[0]):
            pattern = rf"(?<!{word}){pattern}"
        if network is not None or re.match(r"\w", term[-1]):
            pattern = rf"{pattern}(?!{word})"
        return pattern

    def get_schema_operation_parameters(self, view):
        parameters = super().get_schema_operation_parameters(view)
        parameters.append(
            {
                "name": self.mode_param,
                "required": False,
                "in": "query",
                "description": "Use 'exact' to match whole values or words instead of substrings.",
                "schema": {"type": "string", "enum": [self.exact_mode]},
            }
        )
        return parameters
